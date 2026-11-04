# Android12 run822 immutable source fixture

`retained.json.gz` binds complete original common files, the unmodified SUSFS
patch and postimages reconstructed with `susfs_patch_contract.isolated_apply`.
The BakaSU proof is retained verbatim from run822's refresh plan; original public
HTTPS URLs, revisions and SHA-256 hashes are inside the fixture.

- Common: `eb73d8c38cf54ad3e6dcd8d60182390c82925884`
- SUSFS: `f43926dc94b8ffbf9b74321313536600f69367b1`
- Patch SHA-256: `5f8999848a0b1689368d3ae143b8f7199264512ceadf2aae567052bff04494c8`
- BakaSU: `7c383cfeef3a2ac450f2f1273dae74bd50356d31`, version 35235, v4.2.0-rc3

Common blobs and patch were retrieved from their immutable URLs. Baka source
comes from `/home/public-builder/.cache/gki-private-evidence/android12-5.10/run-822/attempt-1/refresh/plan/refresh-plan.json`.
Tests substitute Git object transport only and apply the real patch offline;
these are not a checkout, live source integration, kernel build or runtime proof.
The C harness models kernel primitives; preprocessing removes unavailable includes.

The new dispatchers have Android15 selection semantics, but the stock 5.10
permission/conversion functions take explicit SELinux state arguments. Generated
local implementations preserve those permission checks, allocation/error cleanup
and dispatchers. Policy helpers hold policy_mutex then selinux_hide_mutex across
both conversions and AV computation. Only a live-policy SID escapes setprocattr;
there is no live-policy fallback when the selected backup is unavailable.

Run823 extends the fixture with the full immutable common `fs/exec.c` preimage
and exact `isolated_apply` postimage, plus the immutable Baka `sucompat.c` symbol
inventory. Existing retained fields are unchanged. URLs and SHA-256 hashes are
recorded alongside the bytes. The selected consumer enables SUSFS's native
`KSU_NO_PREINIT` contract because Baka supplies its own ksud exec/read init path.
Only the two separate preinit references disappear; all three native exec hook
declarations/calls remain enabled under `CONFIG_KSU_SUSFS`.

The source-derived link test uses the pinned ZyC17 compiler for AArch64 when
available (otherwise explicitly a host compiler semantic fixture). It uses
actual preprocessed consumer declarations and producer signatures with modeled
bodies; this is a symbol/ABI link probe, not a complete kernel build or runtime
proof. Genuine run823 calibration completed compilation/LTO but failed final
link on the two preinit references. Fresh source integration and host validation
are controller checks; successful kernel linking remains a later build check.
