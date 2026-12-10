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

## Host requirements

Both builders run on Linux. They check the command and compiler requirements below, and the storage of their main locations, before they create a build directory; the remaining 5.10 compiler-cache checks (cache state, temporary directory, ccache interface contract) run later, when the compiler cache is set up:

- Storage: builds need disk-backed storage. The 6.6 builder and launcher, the 5.10 host-tool probe and the 5.10 compiler-cache temporary directory accept only ext4 or xfs; the 5.10 launcher rejects RAM-backed (tmpfs, ramfs, devtmpfs) and unidentified filesystems.
- 5.10 host commands: `awk`, `base64`, `cat`, `chmod`, `cmake`, `cmp`, `cp`, `curl`, `date`, `dd`, `df`, `dirname`, `env`, `find`, `findmnt`, `flock`, `gcc`, `git`, `grep`, `ln`, `make`, `mkdir`, `mktemp`, `mv`, `nproc`, `patch`, `perl`, `python3`, `readlink`, `realpath`, `rm`, `rsync`, `sed`, `sh`, `sha256sum`, `sleep`, `sort`, `tail`, `tar`, `tee`, `timeout`, `touch`, `which` and `zip`, plus an executable `/usr/bin/ccache` (its interface contract, described below, is checked when the compiler cache is set up).
- 5.10 host compiler: `/usr/bin/clang`, `/usr/bin/clang++` and `/usr/bin/ld.lld` must match the SHA-256 values and the version strings pinned in `build-gki-5.10.sh` (`HOST_CLANG_SHA256`, `HOST_CLANGXX_SHA256`, `HOST_LLD_SHA256`, `clang version 23.1.4`, `LLD 23.1.4`). The preflight also compiles, links (`-lelf`, compiler-rt) and runs a small C and C++ probe. A host with another clang build is rejected.
- 6.6 host commands: `awk`, `base64`, `cat`, `chmod`, `cmp`, `cp`, `curl`, `date`, `df`, `find`, `findmnt`, `flock`, `git`, `grep`, `install`, `ln`, `mkdir`, `mv`, `openssl`, `patch`, `perl`, `python3`, `realpath`, `rm`, `rsync`, `sed`, `sha256sum`, `sleep`, `stat`, `timeout` and `unzip`.
- 6.6 free space: at least 120 GiB free on the file systems holding `HOME`, the repository and the Bazel cache. The repository worktree must be clean, including untracked files that are not ignored.
- Sandbox launchers: `bwrap` (bubblewrap) and `findmnt`; the 6.6 launcher also needs `git`, `install`, `python3`, `realpath` and `sha256sum`.
- Network: the builders fetch every pinned source and compare the pinned components with their live upstream references before the build, after compiling and before packaging. If an upstream has moved in a way the reviewed contracts do not accept, the build stops instead of using an unreviewed source. The sandbox launchers unshare every namespace except the network (`bwrap --unshare-all --share-net`), so code running inside them, including pinned upstream setup scripts and the kernel build, can reach services on the host loopback interface and the local network.

## Environment variables

| Variable | Read by | Effect |
|---|---|---|
| `HOME`, `XDG_CACHE_HOME` | all | Base of the default cache, build, lock and sandbox locations (`${XDG_CACHE_HOME:-$HOME/.cache}/gki/...`). |
| `GITHUB_WORKSPACE` | all | Repository root; defaults to the current directory, which must be the exact repository root. |
| `GITHUB_RUN_ID`, `GITHUB_RUN_ATTEMPT` | launchers, 5.10 builder | Optional run identity: part of the default sandbox directory name, passed into the sandbox, and recorded by a 5.10 calibration run. The launchers default them to `0` and `1`. |
| `GKI_BUILD_ROOT` | builders | Build directory. It must not exist yet and must keep the canonical build basename. |
| `GKI_KERNEL_CACHE_DIR` | builders, launchers | Existing kernel source cache. |
| `GKI_TOOLCHAIN_CACHE_DIR` | builders, launchers | ZyC Clang cache (5.10: archive download cache; 6.6: extracted toolchain). |
| `GKI_BAZEL_CACHE_DIR` | 6.6 builder, 6.6 launcher | Bazel disk cache and run-scoped signing-key cache. |
| `GKI_LOCK_DIR` | 6.6 builder | Directory of the build lock file. |
| `GKI_OUTPUT_DIR` | 6.6 builder | Output directory; defaults to the repository root. 5.10 always writes to the repository root. |
| `GKI_CCACHE_DIR`, `GKI_CCACHE_EXPECT_EMPTY` | 5.10 builder, 5.10 launcher | Required compiler cache and its expected initial state; see below. |
| `GKI_NOMOUNT_CACHE_DIR` | builders, launchers, `tools/nomount_contract.py` | Verified NoMount module cache; see below. |
| `GKI_CACHE_REFERENCE_SNAPSHOT` | builders, launchers | Optional earlier `*.cache-correctness.json`. The build compares its own cache-correctness snapshot with it and writes `*.cache-correctness.comparison.json`. Both are checked before the build starts: the reference must be a regular file (6.6 also rejects a symlink), and the 5.10 build refuses an existing comparison file. |
| `GKI_PATCH_REJECTS_DIR` | builders | Optional directory. When a build fails, its `*.rej` patch rejects are copied there before the build directory is removed. |
| `GKI_PATCH_REJECTS_ROOT` | launchers | Optional empty host directory, bound into the sandbox as `GKI_PATCH_REJECTS_DIR`. |
| `GKI_GITHUB_TOKEN_FILE` | `tools/nomount_refresh.py`, launchers | Optional owned regular file, readable only by its owner, with a GitHub token for the public NoMount API lookups. The launchers bind only this file into the sandbox. |
| `GKI_SANDBOX_ROOT` | launchers | Sandbox directory. It must not exist and is removed when the launcher exits. |
| `GKI_BUILD_OUTPUT_DIR` | 6.6 launcher | Host output directory, bound into the sandbox as `GKI_OUTPUT_DIR`; defaults to `<sandbox root>-output`. The 5.10 launcher writes to the repository root. |
| `GKI_CALIBRATION_RESULT_FILE`, `GKI_REFRESH_PLAN_FILE`, `GKI_REFRESH_PLAN_SHA256` | builders, launchers | Component-refresh review only: a new calibration result path, the reviewed refresh plan and its SHA-256. A 6.6 `--source-only` run also checks its sources against `GKI_REFRESH_PLAN_FILE` when set. Ordinary builds must leave them unset. |
| `GKI_DISK_ATTESTATION_FILE` | 6.6 builder | Set only by the 6.6 launcher inside its sandbox. |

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

The URL serves a GitHub Actions artifact through nightly.link and may stop serving it. The ZIP is identified by its file name, size and SHA-256, so an identical copy from any source can be placed in the cache under that file name: `fetch` then verifies it instead of downloading.
Source commit: `ab8c05775122e1363e6cd7809f9ac8375da5092c`; kernel source tree: `49d57aa94105e74102686892b1c27950c2d0a2ca`.
The contract's `module_asset_path` records the canonical source-layout locator; the public helper resolves its filename under the user cache. This source distribution and both kernel ZIPs exclude the module ZIP and `lkmloader`. Only the pinned NoMount kernel source is integrated into the kernel.

Tests use read-only upstream artifacts and task-owned disk scratch; no persistent build caches are needed. See [Running the tests](#running-the-tests).

## Running the tests

The tests run offline with Python 3, bash, git and the usual command-line tools; they need no third-party Python packages. No kernel is built.

Scratch: `TMPDIR` must be an absolute, existing or creatable directory owned by you, without group or other write permission, on disk-backed storage, and not under `/tmp` or `/dev` (`tests/_disk_scratch.py`). `TMP`, `TEMP`, `GKI_TEST_DISK_ROOT`, `GKI_TEST_TMPDIR` and `PYTHONPYCACHEPREFIX` default to `TMPDIR` (the cache prefix to `$TMPDIR/pycache`); when set, they must meet the same rules.

Run the unit tests and the host validator from the repository root:

```sh
python3 -m unittest discover -s tests
bash tests/validate-host-build.sh
```

NoMount artifacts (upstream module ZIPs, verified by size and SHA-256 against the contracts and fixtures that name them):

- `GKI_TEST_NOMOUNT_ASSET`: the current pinned ZIP from the NoMount validation prerequisite above.
- `GKI_TEST_NOMOUNT_ASSET_DIR`: a directory holding every NoMount ZIP named by a contract or fixture `module_asset_path` (the current one and the historical ones). Most component-refresh lifecycle tests need it; without these two variables they fail.
- `GKI_NOMOUNT_CACHE_DIR`: for `tests/validate-host-build.sh`, a scratch cache holding an exact copy of the current ZIP.

Optional inputs; the tests that need them skip without them:

- `NOMOUNT_REWRITE_MODULE`, `NOMOUNT_REWRITE_49BE79A_MODULE`, `NOMOUNT_REWRITE_E5FE8A7_MODULE`: the NoMount v2.1.1 ZIPs for commits 2ef0b15, 49be79a and e5fe8a7 (`tests/test_nomount_source_rewrite.py`, `tests/test_nomount_transport.py`).
- `GKI_RUN830_ASSET`: the ZIP named by `nomount.new.module_asset_path` in `tests/fixtures/android15-run830-source.json.gz` (`tests/test_android15_run830_integration.py`).
- `GKI_BAKASU_AUDIT_REPOSITORY`: a BakaSU Git directory (used as `git --git-dir`, for example a `git clone --mirror`) for the retained-objects test in `tests/test_android15_bakasu_expanded.py`. It must hold the old and new BakaSU commits of that test's fixtures, with `refs/audit/live` pointing at the new commit (the ref the component-refresh tools write when they fetch and `tools/refresh_source_contract.py` reads). The test module also needs `GKI_TEST_NOMOUNT_ASSET_DIR`.

Other optional inputs:

- `GKI_PRIVACY_TERMS_FILE`: an optional private list of extra terms (one per line) that `tests/validate-host-build.sh` rejects in the tree, in addition to its built-in private-path and address checks. The file must be an absolute path to a regular file owned by you with no group or other permissions.
- `GKI_CURRENT_PAIR_OBJECTS`: a JSON object mapping `common`, `BakaSU` and `susfs4ksu` to Git repositories (used as `git -C`) that hold the fixture commits. `tests/test_susfs_current_pair.py` then reads every input from those repositories and checks it against the captured fixture; unset, it uses the fixture alone.
- `GKI_FUSE_BPF_EXACT_SOURCE_ARCHIVE`: a `.tar.gz` of the reviewed kernel source with the SHA-256 `FUSE_BPF_REVIEW_SOURCE_ARCHIVE_SHA256` in `tests/test_wild_upstream_contract.py`. The test then applies the FUSE-BPF backport to it with `patch --fuzz=0`; unset, it reads the patch's own post-image.
- `GKI_TEST_SOURCE_REVIEW_FILE`, `GKI_TEST_SOURCE_REVIEW_SHA256`: a hash-bound original refresh review, read by `tests/test_bakasu_root_core.py` only when a refresh controller reruns it on a rebound plan that has no source transition. Ordinary runs leave them unset.
