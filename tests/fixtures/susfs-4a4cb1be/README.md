# Retained refresh818 identity regression

`retained.json.gz` holds the exact `root_selection.source` from the retained
run-818/attempt-1 refresh plan, its SHA-256, selected SUSFS/common identities,
and the retained super-context adapter record. It is deterministic gzip JSON.

Origin: `/home/public-builder/.cache/gki-private-evidence/android15-6.6/run-818/attempt-1/refresh`.
Read-only diagnosis: `run-vt2gu3ef`, canonical `cc2caf2a`.

- SUSFS: `4a4cb1be85a4694372d3efb9420de69982eac29a`
- Baka: `7c383cfeef3a2ac450f2f1273dae74bd50356d31`
- Common: `712c2cd5cdc1c35470b3142e46622c0a8decc7c4`
- Original patch SHA-256: `f51921782c6b97c30ae5dc34a58b6f5daadb1e5c3e5db7f6d04b53bd3469f4b8`

All seven Baka source files equal the historical fixture byte for byte. Tests
reuse that fixture's common preimages, postimages and original patch after
checking source equality and the retained context adapter record. The old
fixture remains unchanged. No refreshed Git objects are embedded: unit tests
substitute retained bytes for Git transport and assert selected revisions.
These are offline regression checks, not fresh upstream, build or runtime proof.
