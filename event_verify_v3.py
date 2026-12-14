# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }

import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from genlayer import *


@allow_storage
@dataclass
class Proposal:
    proposer: str
    question: str
    claimed_outcome: str
    evidence_urls: str        # comma-joined list of source URLs
    consensus_verdict: str    # SUPPORTED / CONTRADICTED / UNCLEAR (round 1)
    consensus_finding: str    # one-sentence summary of what the sources say
    status: str               # PENDING / REJECTED / OVERTURNED / FINALIZED
    challenge_count: u256
    proposed_at: u256         # unix seconds (transaction time)
    challenge_deadline: u256  # unix seconds; 0 when no window was opened
    finalized_at: u256        # unix seconds; 0 until FINALIZED


@allow_storage
@dataclass
class Challenge:
    event_id: str
    challenger: str
    counter_evidence: str     # comma-joined list of counter-source URLs
    result: str               # UPHELD / FAILED
    finding: str              # one-sentence summary of the round-2 verdict


class EventVerifyV3(gl.Contract):
    """
    EventVerify v3 (Milestone) — adversarial outcome resolution for real-world
    events: propose -> challenge -> finalize.

    WHY V2 EXISTS. EventVerify v1 stored an outcome record in a
    single step: fetch one page, extract the outcome, append the
    record. A Portal steward rejected that design as the same
    "page-rendering + AI extraction + append-only record" mechanism
    already used by an existing submission. v2 replaces it with a
    materially different, reusable mechanism: an optimistic,
    adversarial state machine (the pattern prediction markets such
    as UMA use) in which NO claim becomes final when it is written —
    it must survive public dispute first.

    THE STATE MACHINE. Every event id moves through explicit states:

        propose_outcome
            |-- round-1 consensus CONTRADICTED / UNCLEAR --> REJECTED
            '-- round-1 consensus SUPPORTED --------------> PENDING
        PENDING -- challenge upheld (round-2 consensus) ----> OVERTURNED
        PENDING -- finalize_outcome after the deadline ----> FINALIZED

    1. PROPOSE. Anyone states a question and a CLAIMED outcome for
       an event, citing 1-4 independent evidence URLs. The contract
       does NOT extract an outcome from a page. Instead, validator
       consensus adjudicates the claim itself: the leader reads all
       cited sources and rules SUPPORTED (the sources confirm the
       claim), CONTRADICTED (the sources state a different outcome)
       or UNCLEAR (the sources do not settle it), with a one-sentence
       finding. Every validator independently repeats the ruling,
       and the verdict is recorded only when the independent rulings
       agree under the comparative equivalence principle (same
       verdict, and findings stating the same outcome — the ruling
       is an adjudication, not a page extraction, so byte-identical
       wording is neither expected nor required). A claim consensus
       cannot
       confirm never enters the registry as standing truth: it is
       stored as REJECTED with its verdict, as a public record that
       the claim was made and failed. A SUPPORTED claim enters
       PENDING and opens a challenge window (48 hours by default,
       set at deployment).

    2. CHALLENGE. While the window is open, anyone can dispute a
       PENDING proposal by citing counter-evidence. That triggers a
       SECOND, separate consensus round that weighs the original
       evidence and the counter-evidence together. If the counter-
       evidence wins, the proposal flips to OVERTURNED (terminal).
       If it does not, the proposal stays standing and the failed
       challenge is appended to a public challenge log with its own
       verdict — failed challenges are part of the audit trail, not
       silently dropped.

    3. FINALIZE. After the deadline, anyone can call
       finalize_outcome: an unchallenged (or challenge-surviving)
       PENDING proposal locks as FINALIZED — the only state that
       means "this outcome stood up to public dispute". Finalization
       is purely deterministic (state + transaction time); no AI is
       involved, and calling it early reverts.

    The contract is fully generic: event ids, questions, claims and
    sources are all caller-supplied, so the same mechanism resolves
    sports results, election outcomes, award winners, release dates
    — any real-world outcome that public sources can settle.
    """

    proposals: TreeMap[str, Proposal]
    event_ids: DynArray[str]
    challenges: TreeMap[str, Challenge]
    challenge_count_total: u256
    # Per-event list of global challenge indices (comma-joined), so
    # an event's dispute history can be read without a global scan.
    challenge_index_lists: TreeMap[str, str]
    challenge_window_seconds: u256
    appealed: TreeMap[str, str]  # v3: event_id -> "1" once appeal used
    proposer_index_lists: TreeMap[str, str]  # v3: proposer -> comma-joined event ids

    # Default dispute window: 48 hours, the liveness period style
    # used by optimistic oracles. Deployments may override it via
    # the constructor argument (bounds: 1 minute .. 30 days).
    DEFAULT_WINDOW_SECONDS = 172800

    def __init__(self, challenge_window_seconds: int = 0):
        window = int(challenge_window_seconds)
        if window <= 0:
            window = self.DEFAULT_WINDOW_SECONDS
        if window < 60:
            window = 60
        if window > 30 * 24 * 3600:
            window = 30 * 24 * 3600
        self.challenge_window_seconds = u256(window)
        self.challenge_count_total = u256(0)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _now(self) -> int:
        # Deterministic transaction time. GenVM pins the clock to
        # the transaction timestamp, so the leader and every
        # validator see the same value. Prefer the raw message
        # datetime; fall back to the (equally pinned) stdlib clock.
        try:
            raw = gl.message_raw.get("datetime")
            if raw:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return int(dt.timestamp())
        except Exception:
            pass
        return int(time.time())

    def _validate_event_id(self, event_id: str) -> str:
        cleaned = event_id.strip()
        if len(cleaned) == 0:
            raise Exception("Event id must not be empty")
        if len(cleaned) > 80:
            raise Exception("Event id must be at most 80 characters")
        if "," in cleaned:
            raise Exception("Event id must not contain commas")
        return cleaned

    def _validate_text(self, value: str, label: str, max_len: int) -> str:
        cleaned = value.strip()
        if len(cleaned) == 0:
            raise Exception(f"{label} must not be empty")
        if len(cleaned) > max_len:
            raise Exception(f"{label} must be at most {max_len} characters")
        return cleaned

    def _validate_urls(self, urls_csv: str) -> list:
        parts = [p.strip() for p in urls_csv.split(",")]
        urls = [p for p in parts if p]
        if len(urls) == 0:
            raise Exception("At least one evidence URL is required")
        if len(urls) > 4:
            raise Exception("At most 4 evidence URLs per call")
        for url in urls:
            if not (url.startswith("https://") or url.startswith("http://")):
                raise Exception("Every URL must start with http:// or https://")
            if len(url) > 512:
                raise Exception("Every URL must be at most 512 characters")
        return urls

    def _fetch_sources(self, urls: list) -> str:
        # Runs inside the non-deterministic block: the leader renders
        # each source, and each validator renders them again
        # independently. Each page is capped so the combined evidence
        # stays bounded no matter how many URLs were cited.
        chunks = []
        for i, url in enumerate(urls):
            text = str(gl.nondet.web.render(url, mode="text"))[:3500]
            chunks.append(f"--- SOURCE {i + 1}: {url}\n{text}")
        return "\n\n".join(chunks)

    def _adjudicate_claim(self, question: str, claimed_outcome: str, urls: list) -> dict:
        # Round 1: consensus rules on the CLAIM against its sources.
        # The verdict vocabulary is closed (SUPPORTED / CONTRADICTED /
        # UNCLEAR) so two honest rulings can match exactly.
        def run_ruling() -> str:
            sources = self._fetch_sources(urls)
            task = f"""
You are adjudicating a claimed outcome of a real-world event
against the sources cited for it. Use ONLY the source content
below; never guess and never rely on prior knowledge.

Question:
{question}

Claimed outcome:
{claimed_outcome}

Sources:
{sources}

Respond in JSON:
{{
    "verdict": str // exactly one of:
                  // "SUPPORTED" (the sources clearly confirm the
                  // claimed outcome),
                  // "CONTRADICTED" (the sources clearly state a
                  // different outcome), or
                  // "UNCLEAR" (the sources do not cover the event
                  // or do not settle the outcome).
    "finding": str // ONE short sentence (max 200 chars) stating
                  // what the sources say the actual outcome was,
                  // or that they do not settle it.
}}
It is mandatory that you respond only using the JSON format above,
nothing else. Your output must be only JSON without any formatting
prefix or suffix, perfectly parsable by a JSON parser.
            """
            result = gl.nondet.exec_prompt(task).replace("```json", "").replace("```", "")
            return json.dumps(json.loads(result), sort_keys=True)

        ruling = json.loads(
            gl.eq_principle.prompt_comparative(
                run_ruling,
                principle=(
                    "Both outputs are JSON rulings on the same claimed "
                    "outcome. They are equivalent if the verdict is "
                    "exactly the same and the findings state the same "
                    "actual outcome (same winner and result). Wording, "
                    "punctuation and level of detail may differ."
                ),
            )
        )
        verdict = str(ruling.get("verdict", "UNCLEAR")).strip().upper()
        if verdict not in ("SUPPORTED", "CONTRADICTED", "UNCLEAR"):
            verdict = "UNCLEAR"
        finding = str(ruling.get("finding", "")).strip() or "Sources do not settle the outcome."
        return {"verdict": verdict, "finding": finding[:240]}

    def _adjudicate_challenge(
        self,
        question: str,
        claimed_outcome: str,
        original_urls: list,
        counter_urls: list,
    ) -> dict:
        # Round 2: consensus weighs the original evidence AND the
        # challenger's counter-evidence. The challenge is upheld
        # only if the counter-evidence credibly shows the claimed
        # outcome is wrong (not merely that it discusses a different
        # event, a different date, or an unrelated topic).
        def run_ruling() -> str:
            original = self._fetch_sources(original_urls)
            counter = self._fetch_sources(counter_urls)
            task = f"""
You are adjudicating a DISPUTE over a claimed outcome of a
real-world event. Use ONLY the source content below; never guess
and never rely on prior knowledge.

Question:
{question}

Claimed outcome (currently standing):
{claimed_outcome}

Original evidence cited for the claim:
{original}

Counter-evidence cited by the challenger:
{counter}

The challenge is UPHELD only if the counter-evidence credibly
shows that the claimed outcome is WRONG for this exact event
(for example it reports a different winner or result for the same
event). Counter-evidence about a different event, a different
edition or date, or an unrelated topic does NOT overturn the
claim, and neither does counter-evidence that actually agrees
with the original sources.

Respond in JSON:
{{
    "challenge_upheld": str // exactly one of: "yes" (the counter-
                  // evidence overturns the claim) or "no" (the
                  // claim stands).
    "finding": str // ONE short sentence (max 200 chars) explaining
                  // the ruling.
}}
It is mandatory that you respond only using the JSON format above,
nothing else. Your output must be only JSON without any formatting
prefix or suffix, perfectly parsable by a JSON parser.
            """
            result = gl.nondet.exec_prompt(task).replace("```json", "").replace("```", "")
            return json.dumps(json.loads(result), sort_keys=True)

        ruling = json.loads(
            gl.eq_principle.prompt_comparative(
                run_ruling,
                principle=(
                    "Both outputs are JSON rulings on the same "
                    "challenge. They are equivalent if "
                    "challenge_upheld is exactly the same and the "
                    "findings give the same reason in substance "
                    "(same winning side of the dispute). Wording, "
                    "punctuation and level of detail may differ."
                ),
            )
        )
        upheld = str(ruling.get("challenge_upheld", "no")).strip().lower()
        finding = str(ruling.get("finding", "")).strip() or "The counter-evidence does not overturn the claim."
        return {"upheld": upheld == "yes", "finding": finding[:240]}

    # ------------------------------------------------------------------
    # Public write methods — the state machine
    # ------------------------------------------------------------------

    @gl.public.write
    def propose_outcome(
        self,
        event_id: str,
        question: str,
        claimed_outcome: str,
        evidence_urls: str,
    ) -> None:
        clean_id = self._validate_event_id(event_id)
        if clean_id in self.proposals:
            raise Exception("Event id already exists")
        clean_question = self._validate_text(question, "Question", 300)
        clean_claim = self._validate_text(claimed_outcome, "Claimed outcome", 300)
        urls = self._validate_urls(evidence_urls)

        ruling = self._adjudicate_claim(clean_question, clean_claim, urls)

        now = self._now()
        if ruling["verdict"] == "SUPPORTED":
            status = "PENDING"
            deadline = now + int(self.challenge_window_seconds)
        else:
            # Fail-closed: a claim consensus contradicts, or cannot
            # confirm, is stored as REJECTED and never stands.
            status = "REJECTED"
            deadline = 0

        self.proposals[clean_id] = Proposal(
            proposer=str(gl.message.sender_address),
            question=clean_question,
            claimed_outcome=clean_claim,
            evidence_urls=",".join(urls),
            consensus_verdict=ruling["verdict"],
            consensus_finding=ruling["finding"],
            status=status,
            challenge_count=u256(0),
            proposed_at=u256(now),
            challenge_deadline=u256(deadline),
            finalized_at=u256(0),
        )
        self.event_ids.append(clean_id)
        proposer = str(gl.message.sender_address)
        if proposer in self.proposer_index_lists and self.proposer_index_lists[proposer]:
            self.proposer_index_lists[proposer] = self.proposer_index_lists[proposer] + "," + clean_id
        else:
            self.proposer_index_lists[proposer] = clean_id

    @gl.public.write
    def challenge_outcome(self, event_id: str, counter_evidence: str) -> None:
        clean_id = self._validate_event_id(event_id)
        if clean_id not in self.proposals:
            raise Exception("Event not found")
        proposal = self.proposals[clean_id]
        if proposal.status != "PENDING":
            raise Exception("Only a PENDING proposal can be challenged")
        now = self._now()
        if now > int(proposal.challenge_deadline):
            raise Exception("The challenge window has closed")
        counter_urls = self._validate_urls(counter_evidence)

        ruling = self._adjudicate_challenge(
            proposal.question,
            proposal.claimed_outcome,
            proposal.evidence_urls.split(","),
            counter_urls,
        )

        index = str(int(self.challenge_count_total))
        result = "UPHELD" if ruling["upheld"] else "FAILED"
        self.challenges[index] = Challenge(
            event_id=clean_id,
            challenger=str(gl.message.sender_address),
            counter_evidence=",".join(counter_urls),
            result=result,
            finding=ruling["finding"],
        )
        self.challenge_count_total = u256(int(self.challenge_count_total) + 1)
        if clean_id in self.challenge_index_lists and self.challenge_index_lists[clean_id]:
            self.challenge_index_lists[clean_id] = (
                self.challenge_index_lists[clean_id] + "," + index
            )
        else:
            self.challenge_index_lists[clean_id] = index

        proposal.challenge_count = u256(int(proposal.challenge_count) + 1)
        if ruling["upheld"]:
            proposal.status = "OVERTURNED"
        self.proposals[clean_id] = proposal

    @gl.public.write
    def finalize_outcome(self, event_id: str) -> None:
        clean_id = self._validate_event_id(event_id)
        if clean_id not in self.proposals:
            raise Exception("Event not found")
        proposal = self.proposals[clean_id]
        if proposal.status != "PENDING":
            raise Exception("Only a PENDING proposal can be finalized")
        now = self._now()
        if now < int(proposal.challenge_deadline):
            raise Exception("The challenge window is still open")
        proposal.status = "FINALIZED"
        proposal.finalized_at = u256(now)
        self.proposals[clean_id] = proposal

    # ------------------------------------------------------------------
    # Public view methods
    # ------------------------------------------------------------------

    def _proposal_dict(self, event_id: str, p: Proposal) -> dict:
        return {
            "event_id": event_id,
            "proposer": p.proposer,
            "question": p.question,
            "claimed_outcome": p.claimed_outcome,
            "evidence_urls": p.evidence_urls,
            "consensus_verdict": p.consensus_verdict,
            "consensus_finding": p.consensus_finding,
            "status": p.status,
            "challenge_count": int(p.challenge_count),
            "proposed_at": int(p.proposed_at),
            "challenge_deadline": int(p.challenge_deadline),
            "finalized_at": int(p.finalized_at),
        }

    @gl.public.view
    def get_event(self, event_id: str) -> dict:
        if event_id not in self.proposals:
            raise Exception("Event not found")
        return self._proposal_dict(event_id, self.proposals[event_id])

    @gl.public.view
    def get_status(self, event_id: str) -> dict:
        if event_id not in self.proposals:
            raise Exception("Event not found")
        p = self.proposals[event_id]
        return {
            "event_id": event_id,
            "status": p.status,
            "consensus_verdict": p.consensus_verdict,
            "challenge_count": int(p.challenge_count),
            "challenge_deadline": int(p.challenge_deadline),
        }

    @gl.public.view
    def get_event_count(self) -> int:
        return len(self.event_ids)

    @gl.public.view
    def list_events(self, offset: str, limit: str) -> dict:
        # Paginated summaries over every proposed event, oldest
        # first — the full state machine at a glance.
        try:
            off = int(offset)
            lim = int(limit)
        except Exception:
            raise Exception("offset and limit must be integers")
        if off < 0:
            raise Exception("offset must be >= 0")
        if lim < 1:
            lim = 1
        if lim > 100:
            lim = 100
        total = len(self.event_ids)
        entries = []
        for i in range(off, min(off + lim, total)):
            event_id = self.event_ids[i]
            p = self.proposals[event_id]
            entries.append(
                {
                    "event_id": event_id,
                    "question": p.question,
                    "claimed_outcome": p.claimed_outcome,
                    "status": p.status,
                    "consensus_verdict": p.consensus_verdict,
                    "challenge_count": int(p.challenge_count),
                    "challenge_deadline": int(p.challenge_deadline),
                }
            )
        return {
            "total": total,
            "offset": off,
            "limit": lim,
            "returned": len(entries),
            "entries": entries,
        }

    @gl.public.view
    def get_challenge_count(self) -> int:
        return int(self.challenge_count_total)

    @gl.public.view
    def get_challenge(self, index: str) -> dict:
        if index not in self.challenges:
            raise Exception("Challenge not found")
        c = self.challenges[index]
        return {
            "index": int(index),
            "event_id": c.event_id,
            "challenger": c.challenger,
            "counter_evidence": c.counter_evidence,
            "result": c.result,
            "finding": c.finding,
        }

    @gl.public.view
    def get_event_challenges(self, event_id: str) -> dict:
        # Every challenge ever filed against one event, oldest
        # first, read from the event's own index list.
        if event_id in self.challenge_index_lists and self.challenge_index_lists[event_id]:
            indices = self.challenge_index_lists[event_id].split(",")
        else:
            indices = []
        entries = []
        for idx in indices:
            c = self.challenges[idx]
            entries.append(
                {
                    "index": int(idx),
                    "challenger": c.challenger,
                    "counter_evidence": c.counter_evidence,
                    "result": c.result,
                    "finding": c.finding,
                }
            )
        return {"event_id": event_id, "total": len(entries), "entries": entries}

    @gl.public.view
    def get_challenge_window_seconds(self) -> int:
        return int(self.challenge_window_seconds)


    # --- v3 milestone: one appeal after OVERTURNED + proposer track record ---
    @gl.public.write
    def appeal_outcome(self, event_id: str, appeal_evidence: str) -> None:
        clean_id = self._validate_event_id(event_id)
        if clean_id not in self.proposals:
            raise Exception("Event not found")
        proposal = self.proposals[clean_id]
        if proposal.status != "OVERTURNED":
            raise Exception("Only an OVERTURNED proposal can be appealed")
        if str(gl.message.sender_address) != proposal.proposer:
            raise Exception("Only the original proposer may appeal")
        if clean_id in self.appealed and self.appealed[clean_id] == "1":
            raise Exception("Appeal already used")
        urls = self._validate_urls(appeal_evidence)
        ruling = self._adjudicate_claim(proposal.question, proposal.claimed_outcome, urls)
        self.appealed[clean_id] = "1"
        if ruling["verdict"] == "SUPPORTED":
            proposal.status = "PENDING"
            proposal.challenge_deadline = u256(self._now() + int(self.challenge_window_seconds))
            proposal.consensus_finding = ruling["finding"]
        else:
            proposal.status = "FINAL_OVERTURNED"
        self.proposals[clean_id] = proposal

    @gl.public.view
    def get_proposer_stats(self, proposer: str) -> dict:
        ids = []
        if proposer in self.proposer_index_lists and self.proposer_index_lists[proposer]:
            ids = self.proposer_index_lists[proposer].split(",")
        counts = {}
        for eid in ids:
            st = self.proposals[eid].status
            counts[st] = counts.get(st, 0) + 1
        return {"proposer": proposer, "proposals": len(ids), "by_status": counts,
                "event_ids": ids}
