# Building

This snapshot has exactly two direct build entry points:

- `./build-gki-5.10.sh` builds the pinned Android 12 GKI 5.10 source.
- `./build-gki-6.6.sh` builds the pinned Android 15 GKI 6.6 source.

Run either script from the repository root on a Linux host with the required Android kernel build tools. Builds are large; `HOME` and `XDG_CACHE_HOME` must resolve to disk-backed storage. The scripts reject unsupported or RAM-backed storage. Use the family-neutral `GKI_BUILD_ROOT`, `GKI_KERNEL_CACHE_DIR`, `GKI_TOOLCHAIN_CACHE_DIR`, `GKI_BAZEL_CACHE_DIR`, `GKI_LOCK_DIR`, and `GKI_OUTPUT_DIR` overrides where applicable to select explicit disk-backed locations.

The 5.10 entry point downloads and validates the pinned ZyC Clang 17 archive in `GKI_TOOLCHAIN_CACHE_DIR`. The 6.6 entry point requires `GKI_TOOLCHAIN_CACHE_DIR` to contain the extracted pinned ZyC Clang 18.0.0git-20240124 tree; it validates the compiler and linker hashes and versions before overlaying them onto Kleaf's frozen `clang-r510928` layout.

Each successful build writes a flashable archive and provenance/config records to the repository root by default; GKI 6.6 can instead use `GKI_OUTPUT_DIR`. Cache-correctness, compiler-cache (5.10), runtime-validation, pstore-audit, and Baseband Guard contract records are generated alongside the build outputs. Generated archives, kernel Images, evidence records, and historical binaries must remain untracked.

The source, contract, packaging, Full-LTO, KernelSU/SUSFS, NoMount, and provenance paths are build-verified. The resulting kernels are not boot-tested by this public project.

The optional disk-isolated launchers are `tools/run-gki-5.10-sandbox.sh` and `tools/run-gki-6.6-sandbox.sh`. Their sandbox home is `/home/gki`; their temporary directory is a bind from verified disk-backed storage.
