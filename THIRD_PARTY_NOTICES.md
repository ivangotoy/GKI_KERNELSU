# Licensing and third-party provenance

Copyright (C) 2026 Ivan Angelov

Ivan Angelov's original modifications and newly authored material in this public snapshot are offered under **GPL-2.0-only**, whose full text is in [`LICENSE`](LICENSE).

That grant does **not** relicense third-party material. Files copied from, derived from, or generated from third-party projects remain subject to their original copyright notices and license terms. SPDX identifiers and notices embedded in individual files take precedence. Project names and trademarks remain the property of their owners.

## Principal upstream sources

| Component | Source | Use in this snapshot |
|---|---|---|
| WildKernels GKI KernelSU SUSFS | https://github.com/WildKernels/GKI_KernelSU_SUSFS | Upstream baseline and build logic; no repository-wide license was declared upstream when this snapshot was prepared. |
| Android Clang prebuilts | https://android.googlesource.com/platform/prebuilts/clang/host/linux-x86 | Manifest-pinned official `clang-r510928` for Android 15; upstream toolchain terms apply. |
| Android Common Kernel | https://android.googlesource.com/kernel/common | GKI 5.10 and 6.6 kernel source selected by the pinned manifests. |
| KernelSU-Next | https://github.com/KernelSU-Next/KernelSU-Next | Kernel root integration. |
| SUSFS | https://gitlab.com/simonpunk/susfs4ksu | Kernel filesystem-hiding integration. |
| NoMount | https://github.com/maxsteeel/nomount | Built-in NoMount v2.1.0 integration. |
| AnyKernel3 | https://github.com/osm0sis/AnyKernel3 | Flashable package framework. |
| Baseband Guard | https://github.com/vc-teahouse/Baseband-guard | Baseband protection integration. |
| DroidSpaces | https://github.com/ravindu644/Droidspaces-OSS | Namespace and container feature integration. |
| Android 12 FUSE-BPF reference | https://github.com/Anything-at-25-00/android_kernel_common_android12-5.10 | GKI 5.10 FUSE-BPF backport provenance. |

Exact source commits, patch hashes, toolchain identities, and manifest revisions are recorded in the tracked build contracts and reproducibility metadata. Bundled patch files retain their own authorship headers where supplied.

Because the WildKernels upstream baseline did not declare a repository-wide license, users must independently verify that they have the rights needed for any use beyond reading, reviewing, or exercising rights granted by the licenses of individual components. This notice makes no representation that Ivan Angelov can grant rights in third-party material.

## NoMount and SUSFS source distribution

NoMount module binaries, including `lkmloader`, are not bundled in this source snapshot or either kernel release ZIP. The exact upstream module is a separately fetched validation prerequisite; its URL, size and SHA-256 are documented in BUILDING.md and the NoMount contract. Fetching it does not grant a new license to third-party material. NoMount kernel source is fetched at the pinned upstream commit and retains its upstream terms.

The two bundled SUSFS coexistence patches come from https://gitlab.com/pershoot/susfs4ksu.git at commits `4f438ef502a64188a0c84cf1e86caa277583c4b9` and `4719dc0a051a7a3adaedeb59f95b841727be0b67`. Their original authorship headers and byte identities are retained; the contract records source commits, patch hashes and resulting blob identities. The original-contribution license does not relicense those patches or upstream source.
