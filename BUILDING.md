# Building

This snapshot has exactly two direct build entry points:

- `./build-gki-5.10.sh` builds the pinned Android 12 GKI 5.10 source.
- `./build-gki-6.6.sh` builds the pinned Android 15 GKI 6.6 source.

Run either script from the repository root on a Linux host with the required Android kernel build tools. Builds are large; `HOME` and `XDG_CACHE_HOME` must resolve to disk-backed storage. The scripts reject unsupported or RAM-backed storage. Use the family-neutral `GKI_BUILD_ROOT`, `GKI_KERNEL_CACHE_DIR`, `GKI_TOOLCHAIN_CACHE_DIR`, `GKI_BAZEL_CACHE_DIR`, `GKI_LOCK_DIR`, and `GKI_OUTPUT_DIR` overrides where applicable to select explicit disk-backed locations.

The 5.10 entry point downloads and validates the pinned ZyC Clang 17 archive in `GKI_TOOLCHAIN_CACHE_DIR`. The 6.6 entry point requires `GKI_TOOLCHAIN_CACHE_DIR` to contain the extracted pinned ZyC Clang 18.0.0git-20240124 tree; it validates the compiler and linker hashes and versions before overlaying them onto Kleaf's frozen `clang-r510928` layout.

The 6.6 builder also requires an existing Android 15/6.6 repo source cache at `${XDG_CACHE_HOME:-$HOME/.cache}/gki/kernel-6.6`, or at `GKI_KERNEL_CACHE_DIR`. The resolver checks ownership, disk storage, symlink safety, the kernel Makefile and manifest family before use; it never modifies that cache. If the default is absent, it searches only immediate `gki-kernel-cache*` entries under the generic cache root and requires exactly one suitable match. The build verifies the copied source against the pinned immutable manifest before compiling.

Each successful build writes `gki-a12-<actual-version>.zip` or `gki-a15-<actual-version>.zip`, a flashable archive and provenance/config records to the repository root by default; GKI 6.6 can instead use `GKI_OUTPUT_DIR`. Cache-correctness, compiler-cache (5.10), runtime-validation, pstore-audit, and Baseband Guard contract records are generated alongside the build outputs. Generated archives, kernel Images, evidence records, and historical binaries must remain untracked.

The reviewed source baseline produced Android 12 5.10.269 from commit `dceafd90846d6e91c7b26b52bd0f5fbdb7e0348a` and Android 15 6.6.142 from commit `25396810b0eb7d859d19e11c486ccc42ffd62272`. This public projection adapts the reviewed implementation at `a09c1f08d2817b69e1bfe3ad976a61799a803434` for generic paths and source distribution. Historical calibration hashes are preserved, not regenerated. No kernels were built or boot-tested from this projection.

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

The cache defaults to `${XDG_CACHE_HOME:-$HOME/.cache}/gki/nomount`; `GKI_NOMOUNT_CACHE_DIR` selects another absolute disk-backed user cache. Setup requires curl and findmnt, rejects symlinks and unsupported storage, and verifies the ZIP size, SHA-256, structure and module properties before installing it. An existing invalid file fails validation instead of being replaced. Imports never fetch or require module bytes; build/preflight validation consumes the verified cache prerequisite.

Upstream URL: https://nightly.link/maxsteeel/nomount/actions/runs/34186834674/NoMount-v2.0.0-dev-f7f7caa-411.zip

Size: `245686` bytes. SHA-256: `9dab72bb9240bddd0b561e1e4e08c0983180c86f543a04cb373dd51e6ba24c85`.
Source commit: `f7f7caaf814b3aa35bedd0bd2166c7b838f40763`; kernel source tree: `15981d75406f840d408bad5edfcd2b2352e91929`.
The unchanged contract's `module_asset_path` records the canonical source-layout locator; the public helper resolves its filename under the user cache. This source distribution and both kernel ZIPs exclude the module ZIP and `lkmloader`. Only the pinned NoMount kernel source is integrated into the kernel.

Tests can use a read-only upstream artifact through `GKI_TEST_NOMOUNT_ASSET`, with `TMPDIR` and `GKI_TEST_DISK_ROOT` pointing to task-owned disk scratch. Populate a scratch `GKI_NOMOUNT_CACHE_DIR` with an exact copy for the host validator; no persistent build caches are needed for tests.
