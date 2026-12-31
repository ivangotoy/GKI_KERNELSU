# Licensing and third-party provenance

Copyright (C) 2026 Ivan Angelov

Ivan Angelov's original modifications and newly authored material in this repository are offered under **GPL-2.0-only**, whose full text is in [`LICENSE`](LICENSE).

That grant does **not** relicense third-party material. Files copied from, derived from, or generated from third-party projects remain subject to their original copyright notices and license terms. SPDX identifiers and notices embedded in individual files take precedence. Project names and trademarks remain the property of their owners.

## Principal upstream sources

| Component | Source | Use in this repository |
|---|---|---|
| WildKernels GKI KernelSU SUSFS | https://github.com/WildKernels/GKI_KernelSU_SUSFS | Upstream baseline and build logic; no repository-wide license was declared upstream when this repository was prepared. |
| WildKernels kernel patches | https://github.com/WildKernels/kernel_patches | Kernel patch set fetched at the pinned commit. |
| Android Clang prebuilts | https://android.googlesource.com/platform/prebuilts/clang/host/linux-x86 | Manifest-pinned `clang-r510928` checkout for Android 15; the GKI 6.6 build overlays kernel.org LLVM 18.1.8 at that path; files LLVM does not ship (libc++, extra LLVM tools) stay from this checkout. Upstream toolchain terms apply. |
| kernel.org LLVM | https://cdn.kernel.org/pub/tools/llvm/ | Prebuilt LLVM `17.0.6` (`llvm-17.0.6-x86_64.tar.xz`) for GKI 5.10 and `18.1.8` (`llvm-18.1.8-x86_64.tar.xz`) for GKI 6.6. Upstream LLVM terms (Apache-2.0 with LLVM exceptions) apply. |
| Android Common Kernel | https://android.googlesource.com/kernel/common | GKI 5.10 and 6.6 kernel source selected by the pinned manifests. |
| BakaSU | https://github.com/Baka-SU/BakaSU | Kernel root integration, fetched from the fork https://git.digtvbg.com/ivangotoy/BakaSU.git. |
| SUSFS | https://gitlab.com/simonpunk/susfs4ksu | Kernel filesystem-hiding integration. |
| NoMount | https://github.com/maxsteeel/nomount | Built-in NoMount integration, fetched from the fork https://git.digtvbg.com/ivangotoy/nomount.git. |
| AmneziaWG | https://github.com/amnezia-vpn/amneziawg-linux-kernel-module | In-tree driver patch `patches/amneziawg-v3.1.20260906-in-tree.patch`; GPL-2.0, `COPYING` is part of the patch. |
| AnyKernel3 | https://github.com/osm0sis/AnyKernel3 | Flashable package framework, fetched from the WildKernels fork https://github.com/WildKernels/AnyKernel3. |
| USB mass storage DVD support | https://github.com/ravindu644/USB-Arsenal | Patches `patches/android*-mass-storage-dvd.patch`: PiKVM DVD emulation by Maxim Devaev in the GKI port of USB-Arsenal; the 5.10 patch also has `forced_eject` as backported in https://github.com/nikakvo/GKI_Kernel_SukiSU; GPL-2.0. |
| Baseband Guard | https://github.com/vc-teahouse/Baseband-guard | Baseband protection integration. |
| DroidSpaces | https://github.com/ravindu644/Droidspaces-OSS | Namespace and container feature integration. |
| Android 12 FUSE-BPF reference | https://github.com/Anything-at-25-00/android_kernel_common_android12-5.10 | GKI 5.10 FUSE-BPF backport provenance. |

Exact source commits and manifest revisions are pinned in `upstreams.json` and `manifests/`; the LLVM archives are pinned by sha256 in `build-gki.sh` and `tools/llvm_toolchain.py`. Bundled patch files retain their own authorship headers where supplied.

Because the WildKernels upstream baseline did not declare a repository-wide license, users must independently verify that they have the rights needed for any use beyond reading, reviewing, or exercising rights granted by the licenses of individual components. This notice makes no representation that Ivan Angelov can grant rights in third-party material.

No NoMount module binaries, including `lkmloader`, are bundled in this repository.
