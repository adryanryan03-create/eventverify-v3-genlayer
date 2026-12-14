# EventVerify v3 — Appeal Lifecycle & Proposer Track Record (Milestone)

Milestone upgrade of EventVerify (adversarial outcome resolution:
propose -> challenge -> finalize, accepted as EventVerify Studio Project +
EventVerify v2 IC). v3 adds: (1) a one-shot appeal for the original proposer
after an OVERTURNED verdict — fresh evidence is re-adjudicated by consensus;
SUPPORTED reopens a challenge window, otherwise the outcome locks as
FINAL_OVERTURNED; (2) a public proposer track record —
`get_proposer_stats` returns proposal counts by status, computed
deterministically from stored records.

## Live deployment (StudioNet)

- Contract: `0xfC095bf38d7F56e8ccC3b1952FE40D3FF47baa4F`
- Explorer: https://explorer-studio.genlayer.com/address/0xfC095bf38d7F56e8ccC3b1952FE40D3FF47baa4F
- Previous version: https://github.com/adryanryan03-create/eventverify-genlayer
