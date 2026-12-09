# Building

This snapshot has exactly two direct build entry points:

- `./build-gki-5.10.sh` builds the pinned Android 12 GKI 5.10 source.
- `./build-gki-6.6.sh` builds the pinned Android 15 GKI 6.6 source.

Both also accept `--source-only NEW_DISK_DIRECTORY` (described below) and `--help`, which prints the usage and exits 0. Any other argument prints the usage to stderr and exits 2 before any check, download or build step. The sandbox launchers accept only `--help`.

Run either script from the repository root on a Linux host with the required Android kernel build tools. Builds are large; `HOME` and `XDG_CACHE_HOME` must resolve to disk-backed storage. The scripts reject unsupported or RAM-backed storage. Use the family-neutral `GKI_BUILD_ROOT`, `GKI_KERNEL_CACHE_DIR`, `GKI_TOOLCHAIN_CACHE_DIR`, `GKI_BAZEL_CACHE_DIR`, `GKI_LOCK_DIR`, and `GKI_OUTPUT_DIR` overrides where applicable to select explicit disk-backed locations.

The 5.10 entry point downloads and validates the pinned ZyC Clang 17 archive in `GKI_TOOLCHAIN_CACHE_DIR`. The 6.6 entry point requires the extracted pinned ZyC Clang 18 cache at `GKI_TOOLCHAIN_CACHE_DIR` (default `${XDG_CACHE_HOME:-$HOME/.cache}/gki/toolchain/zyc18`). See `tools/zyc18_toolchain.py` for the immutable archive URL and hashes. It checks the pinned `clang` and `ld.lld` hashes and versions, then overlays the cached payload at the manifest clang path, retaining the pinned Kleaf selectors. Only the 6.6 sandbox launcher verifies every cached file against the pinned archive, which it expects beside the cache directory (`tools/zyc18_toolchain.py verify-cache`). Both families retain Full LTO.

The 6.6 builder also requires an existing Android 15/6.6 repo source cache at `${XDG_CACHE_HOME:-$HOME/.cache}/gki/kernel-6.6`, or at `GKI_KERNEL_CACHE_DIR`. The resolver checks ownership, disk storage, symlink safety, the kernel Makefile and manifest family before use; it never modifies that cache. If the default is absent, it searches only immediate `gki-kernel-cache*` entries under the generic cache root and requires exactly one suitable match. The build verifies the copied source against the pinned immutable manifest before compiling.

Each successful build writes `gki-a12-<actual-version>.zip` or `gki-a15-<actual-version>.zip`, a flashable archive and provenance/config records to the repository root by default; GKI 6.6 can instead use `GKI_OUTPUT_DIR`. Cache-correctness, compiler-cache (5.10), runtime-validation, pstore-audit, and Baseband Guard contract records are generated alongside the build outputs. Generated archives, kernel Images, evidence records, and historical binaries must remain untracked.

This public projection adapts frozen build inputs at `bcc9c39fa0d58027739dae3cb07baa6e01c98db9`, following the October 12 projection of `eed8ec93bcb89ed35cbfd596331230dc85807e9e`. Android 12 is 5.10.272 at `8059ae219630120955ce6281668ffa709fd87521`; Android 15 remains 6.6.144 with its updated immutable manifest. The refresh reports and approvals retain their original source, calibration, run and hash identities. They do not attest a build of this public checkout. No kernels were built or boot-tested from this projection. The source candidate is for `gki-release-20261104`.

Public direct builds validate three ordered BakaSU pin-integrity phases, source-adapter evidence and the live component contracts. Private snapshot/freeze authority is not distributed. The Android 15 build epoch follows the validated UTC patch month; a month change requires calibration. The `--source-only NEW_DISK_DIRECTORY` entry mode exercises source integration without compiling; the destination must be new, owned disk scratch. Both builders run the resource guard before compilation.

The optional disk-isolated launchers are `tools/run-gki-5.10-sandbox.sh` and `tools/run-gki-6.6-sandbox.sh`. Their sandbox home is `/home/gki`; their temporary directory is a bind from verified disk-backed storage.

## 5.10 compiler cache setup

Both the 5.10 entry point and its sandbox launcher require `GKI_CCACHE_DIR` to name an absolute, existing, user-owned directory, not a symlink, on ext4 or xfs. For first use, select an empty directory and run:

```sh
export GKI_CCACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/gki/ccache-5.10"
mkdir -p -m 700 -- "$GKI_CCACHE_DIR"
export GKI_CCACHE_EXPECT_EMPTY=true
```

For reuse, keep the same nonempty directory and run `export GKI_CCACHE_EXPECT_EMPTY=false`. These literal values assert the initial state: `true` requires empty; `false` requires nonempty. Never delete cache contents to satisfy the assertion; select a new empty directory for a fresh cache. The builder creates the cache's temporary directory after checking this state.

An executable `/usr/bin/ccache` must pass `tools/ccache_contract.py`: the first `--version` line must start with `ccache version ` followed by a nonempty version; `--zero-stats`, `--print-stats`, and `--show-config` must succeed. Statistics must have unique tab-separated names and unsigned decimal values, including `cache_miss`, `direct_cache_hit`, and `preprocessed_cache_hit`. Configuration must report the selected `cache_dir` and `temporary_dir`, the supplied `CCACHE_BASEDIR` (the builder's home), `compiler_check = content`, and `hash_dir = false`. The builder supplies these settings; compatibility is checked by interface, with no minimum version check or uncached fallback. Preflight resets statistics, so standalone checks must use disposable disk scratch rather than a persistent cache.

## NoMount validation prerequisite

Before building or running the host validator, explicitly fetch the exact upstream artifact:

```sh
python3 tools/nomount_contract.py fetch .github/config/nomount.json
```

The cache defaults to `${XDG_CACHE_HOME:-$HOME/.cache}/gki/nomount`; `GKI_NOMOUNT_CACHE_DIR` selects another absolute disk-backed user cache. Setup requires curl and findmnt, rejects symlinks and unsupported storage, and verifies the ZIP size, SHA-256, structure and module properties before installing it. An existing invalid file fails validation instead of being replaced. Imports never fetch or require module bytes; build/preflight validation consumes the verified cache prerequisite. A reviewed component refresh validates candidate module bytes in its scratch input directory and updates the source contract; it does not vendor module ZIPs or populate the public build cache. Fetch the newly approved contract explicitly before building.

Upstream URL: https://nightly.link/maxsteeel/nomount/actions/runs/41786594965/NoMount-v2.2.0-dev-ab8c057-640.zip

Size: `491972` bytes. SHA-256: `4f45b9dafc3fdd53741aa1c0b04428225153c92c0fad75bb184c79171d708c71`.
Source commit: `ab8c05775122e1363e6cd7809f9ac8375da5092c`; kernel source tree: `49d57aa94105e74102686892b1c27950c2d0a2ca`.
The contract's `module_asset_path` records the canonical source-layout locator; the public helper resolves its filename under the user cache. This source distribution and both kernel ZIPs exclude the module ZIP and `lkmloader`. Only the pinned NoMount kernel source is integrated into the kernel.

Tests can use a read-only upstream artifact through `GKI_TEST_NOMOUNT_ASSET`, with `TMPDIR` and `GKI_TEST_DISK_ROOT` pointing to task-owned disk scratch. Populate a scratch `GKI_NOMOUNT_CACHE_DIR` with an exact copy for the host validator; no persistent build caches are needed for tests.
