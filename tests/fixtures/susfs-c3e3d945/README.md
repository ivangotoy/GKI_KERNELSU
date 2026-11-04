# Retained Android15 source regression

`retained.json.gz` contains the unmodified Baka source proof, four original
common files, their actual SUSFS postimages, the original SUSFS patch, and the
retained offline diagnosis checks. It is deterministic gzip JSON, not generated
kernel or compilation evidence.

Origin: `/home/public-builder/.cache/codex-work/hcodex/worker-3jkt8r2v/refresh811-diagnosis`.

- SUSFS: `c3e3d945879209ac66fa1caaaaf03474495ce161`
- Patch SHA-256: `f51921782c6b97c30ae5dc34a58b6f5daadb1e5c3e5db7f6d04b53bd3469f4b8`
- Common: `712c2cd5cdc1c35470b3142e46622c0a8decc7c4`
- Baka: `896e8981e0ed76ec14d1dcb39ab793438b304886`

Tests apply the real four-file patch offline, using the existing super-context
adapter, and check every resulting byte against the retained postimages. Git
object transport is substituted with these retained bytes in integration tests;
no new fetch or Git checkout is represented. The compiler harness links real
generated policy helpers against real consumer declarations, with explicitly
modeled policy primitives. Separate preprocessing checks inspect active real
translation-unit definitions with unavailable includes removed. Neither check
is a kernel compile, boot, or runtime policy validation.
