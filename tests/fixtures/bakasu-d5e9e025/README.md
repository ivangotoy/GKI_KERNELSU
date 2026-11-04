# Fresh current BakaSU compatibility fixture

`source.json.gz` contains exact Git blobs from the complete bare audit object
store `bakasu-current.git`, fetched by the trusted host over public HTTPS on
2026-10-25. Selected ref: `refs/audit/live`, commit
`d5e9e025b8b49155f8014684d64c91742b465f65`; count 4552; reachable tag
`v4.2.0-rc3` at `239e1e8871b8fcd51a6e5b3002e0ba522fdd99fb`.
The seven source proof files and the native runner dependency closure carry
individual SHA-256 values and dependency Git modes. The UAPI link stores its
link text separately from the captured `uapi/` target files. `exec_base` is the
exact `fs/exec.c` Git blob at common `712c2cd5cdc1c35470b3142e46622c0a8decc7c4`. Gzip has deterministic mtime 0. This is a fresh source
observation, not a reconstruction of failed run826 and not build evidence.

Compared with `7c383cfeef3a2ac450f2f1273dae74bd50356d31`:

- The eight-argument context conversion, live-policy RCU interval, original SID
  and return-code outputs, backup policy creation and destructor are retained.
  `rules.c` and `ksu.h` are byte-identical. The three policy helper declarations
  become private; compatibility wrappers remain in the same translation unit.
- The upstream SUSFS dispatch functions are now exported; our reviewed SUSFS
  consumers still own their local static dispatch functions and call locked
  wrappers. Each complete operation holds policy_mutex then selinux_hide_mutex;
  missing/stopped policy returns EAGAIN and never falls back to live policy.
  setprocattr uses the original SID only after both conversions succeed.
- ksud's exec filename becomes mutable. `user_arg_ptr` and its reader move into
  compat/kernel_compat.h. The read-hook ABI stays unchanged. Initialization now
  releases the native preinit runner on second-stage/zygote paths and applies
  forced features after policy backup. Module RC search adds /metadata/vold,
  and init.rc matching uses the mounted path instead of source dentry name.
- Native preinit supplies SUSFS's setup/post-exec signatures, one-shot runner
  ownership and failure cleanup. Core init/exit and the runner Makefile own its
  lifecycle. Current Android15 keeps the existing SUSFS preinit guards and calls
  active; the historical KSU_NO_PREINIT adaptation stays limited to old sources.
  Upstream Kbuild requires installed target UAPI headers to build its runner;
  compilation and availability of those headers remain untested here.
- Kbuild retains shell_su_adb_only and module_blacklist and its CONFIG_KSU guard
  for code generation. The upstream compatibility Makefile has already removed
  its obsolete terminal error; its remaining checks are preserved byte for byte.

Tests reuse exact reviewed SUSFS/common fixtures. Git transport and calibration
in lifecycle tests are explicitly synthetic. The separate offline snapshot in
the task evidence used the actual complete Git object store and tag ancestry.
Android12 remains bound to its existing producer and initialization behavior.

The correction derives common-exit recovery, accepts runner fd 0, and replaces
local-only header opt-out with explicit failure and actual runner preprocessing.
`exec-failure-harness.c` injects failures into the extracted consumer and producer
bodies on the host. It checks cleanup/retry behavior; it is not a target kernel
compile or boot result. Missing/partial UAPI tests exercise Make parsing and
runner preprocessing; they do not establish candidate header availability.
