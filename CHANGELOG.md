# Changelog

This changelog starts in December 2026; earlier changes are recorded only in the Git log.

## Unreleased

### Changed
- `build-gki-5.10.sh`, `build-gki-6.6.sh`, `tools/run-gki-5.10-sandbox.sh` and `tools/run-gki-6.6-sandbox.sh` accept `--help` (or `-h`), which prints the usage and exits 0. Any other unknown argument now prints the usage to stderr and exits 2 before any check, download or build step; previously it was ignored and a full build started. `--source-only NEW_DISK_DIRECTORY` and running without arguments are unchanged.
- `build-gki-5.10.sh` checks the host commands its full build runs (including `cmake`, `gcc`, `make`, `nproc`, `rsync`, `zip`, `patch`, `curl` and the `cat`, `dd`, `perl`, `sh`, `tar` and `which` the hermetic kernel build environment of the pinned `kernel/build` takes from the host) before it creates the build directory or contacts the network, as `build-gki-6.6.sh` already did. It also requires an executable `/usr/bin/ccache` at that point; previously a missing `/usr/bin/ccache` was found only when the compiler cache was set up, after the kernel source sync. The ccache interface contract is still checked when the compiler cache is set up. A missing tool now fails in seconds with `required command is missing: <tool>` instead of after the kernel source sync.
- A missing NoMount test artifact now fails with a message naming the variable to set, the exact ZIP file, its upstream URL, size and SHA-256, instead of a bare `KeyError` for `GKI_TEST_NOMOUNT_ASSET` or `GKI_TEST_NOMOUNT_ASSET_DIR`. The tests still fail rather than skip.
- With `GKI_CACHE_REFERENCE_SNAPSHOT` set, a direct `build-gki-5.10.sh` run now refuses a missing reference file or a leftover `*.cache-correctness.comparison.json` before it creates the build directory, and a direct `build-gki-6.6.sh` run refuses a missing or symlinked reference file before it validates and fetches sources. Previously both were found only after the kernel was built. The sandbox launchers already checked the reference file up front.
- `build-gki-6.6.sh` no longer hangs when `GKI_TOOLCHAIN_CACHE_DIR` is a relative path or an absolute path whose top-level directory does not exist: the disk and free-space checks now fall back to `.` or `/` as the nearest existing parent instead of looping forever.
- `build-gki-6.6.sh` reports `malformed selected source/version/manifest identity` when its target config cannot be read or lacks the identity fields; previously it stopped with an `unbound variable` error.
- The component-refresh tools keep the permissions of the files they rewrite or restore on rollback. Previously `tools/refresh_android12_components.py` left `build-gki-5.10.sh` and `tests/validate-host-build.sh` without their executable bit, and both tools restored a rolled-back deleted file with default permissions.
- A direct `build-gki-6.6.sh` run with a frozen calibration from another month now stops with `Wild build month requires recalibration` before it fetches sources; previously the same refusal came only after the kernel source sync.
- `build-gki-6.6.sh` also checks `cat`, `date`, `find` and `sleep` at preflight; previously a host without one of them failed only after the kernel source sync or the build.
- The sandbox launchers write a calibration result to the file named by `GKI_CALIBRATION_RESULT_FILE`. Previously the build inside the sandbox always wrote `calibration.json` in that file's directory, so any other file name ended with `calibration result missing or unsafe` after a complete calibration build.
- A 6.6 calibration result that fails validation is removed instead of being left at `GKI_CALIBRATION_RESULT_FILE`.
- A failed component-refresh `discover` removes the NoMount ZIP it downloaded next to the plan output. Previously the ZIP stayed, and a new review with another audit directory but the same output directory failed when it tried to download the ZIP again.
- The tests no longer need PyYAML: `tests/test_wild_oct29.py` imported it only for an unused helper, so on a host without PyYAML the whole module failed to import and none of its tests ran.
- `tests/test-compiled-config-inventory.py` is renamed `tests/test_compiled_config_inventory.py`, so `python3 -m unittest discover -s tests` now runs its tests too; the separate `python3 tests/test-compiled-config-inventory.py` command is gone (the renamed file still runs on its own).

### Documentation

- BUILDING.md says the sandbox launchers share the host network, that an identical NoMount ZIP can be placed in the cache when its nightly.link URL no longer serves it, what `GKI_BAKASU_AUDIT_REPOSITORY` must hold (including `refs/audit/live`), and documents the optional `GKI_CURRENT_PAIR_OBJECTS` and `GKI_FUSE_BPF_EXACT_SOURCE_ARCHIVE` test inputs.
- `THIRD_PARTY_NOTICES.md` names what the builds use: BakaSU instead of KernelSU-Next, NoMount v2.2.0 instead of v2.1.0, new ZyC Clang 17 and 18 rows, the WildKernels AnyKernel3 fork the build fetches, the ZyC 18 overlay at the `clang-r510928` path, and the two pershoot SUSFS patches as historical test fixtures rather than applied patches.
- BUILDING.md lists the host requirements both builders enforce (commands, the pinned 5.10 host compiler, storage, free space, network) and documents every environment variable the builders and sandbox launchers read.
- BUILDING.md has a Running the tests section: the commands, the scratch-directory rules, and every artifact and optional variable the tests read (including `GKI_TEST_NOMOUNT_ASSET_DIR`, which most refresh lifecycle tests need).
