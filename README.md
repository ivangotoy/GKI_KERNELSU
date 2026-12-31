# GKI KernelSU + SUSFS

Generic Kernel Image builds. Compatibility is determined by the Android/GKI kernel family, KMI generation, and page size - not by a device name.

## GKI 5.10

| Feature | What it is |
|---|---|
| GKI base | Android 12 GKI android12-5.10-lts, KMI 9, 4 KiB pages. The exact LTS version and commit are pinned in `upstreams.json`. |
| BakaSU | Kernel-based root support; use BakaSU Manager. |
| SUSFS | Kernel hooks for root hiding. |
| NoMount v2 | Built-in VFS path redirection. |
| Baseband Guard | Restricts access to baseband interfaces. |
| DroidSpaces | Android virtualization and container compatibility patches. |
| NTSync | Fast Windows-compatible synchronization primitives; `/dev/ntsync` is usable by apps (mode 0666, `gpu_device` SELinux label, applied once ueventd creates the node). |
| FUSE-BPF | BPF-backed FUSE redirection and passthrough support. |
| BBRv3 | BBR and BBRv3 TCP congestion control, built in and selectable at runtime; the default is cubic. Each socket owns its BBRv3 state (a cloned socket never uses or frees its parent's), and the loss hook is dispatched by a congestion-control flag. |
| WireGuard | Built-in WireGuard VPN support. |
| AmneziaWG | Built-in AmneziaWG next to WireGuard: a WireGuard fork with junk packets, randomized headers and padding against deep packet inspection. Configure with `awg` and `awg-quick` from amneziawg-tools. |
| nftables | Built-in nf_tables (inet, IPv4, IPv6, ARP and netdev families; NAT, masquerade, redirect, conntrack, FIB, reject, socket, TPROXY, `nft_compat` for iptables-nft). `struct net` keeps the stock layout; the bridge family stays off because it would change it. |
| More TCP congestion control | BIC, Westwood and H-TCP, built in and selectable at runtime. |
| Advanced networking | IPSet, netfilter extras, IPv6 NAT and MASQUERADE, REJECT, TTL/hop-limit, MACVLAN, FQ, FQ-CoDel, CAKE, PIE and FQ-PIE. |
| USB serial | FTDI, CP210x, CH341 and CDC-ACM drivers built in: `/dev/ttyUSB*` and `/dev/ttyACM*` for root tools and containers. |
| USB drive and CD/DVD | The phone as USB drive or optical drive (configfs mass storage); a CD-ROM image over 2.2 GB is shown as a DVD instead of being cut. ISO9660, Joliet and UDF images can be mounted on the phone. |
| CIFS | SMB network filesystems with xattr and POSIX support. |
| NFSv4 client | NFS 4.0, 4.1 and 4.2 client built in (no NFS server, no NFSv2/v3); BakaSU lets the kernel bind the reserved source port the client needs. |
| Namespaces | User, PID, IPC, and related namespace support. Creating a user namespace requires CAP_SYS_ADMIN, so root container launchers keep working while unprivileged processes cannot create one. |
| OverlayFS | Layered filesystem support. |
| Unicode fix | Case-insensitive lookups handle characters with an empty decomposition, such as zero-width spaces. |
| ptrace fix | A ptrace stop carries its own event message, not one set before the stop. |
| BTF and tracing | BTF, kallsyms, kprobes, uprobes, and BPF events. |
| ARM64 optimizations | Memory prefetch and 16-byte clear-page alignment. |
| Full LTO | Full Clang LTO with ThinLTO disabled. |

## GKI 6.6

| Feature | What it is |
|---|---|
| GKI base | Android 15 GKI android15-6.6-lts, KMI 8, 4 KiB pages. The exact LTS version and commit are pinned in `upstreams.json`. |
| BakaSU | Kernel-based root support; use BakaSU Manager. |
| SUSFS | Kernel hooks for root hiding. |
| NoMount v2 | Built-in VFS path redirection. |
| Baseband Guard | Restricts access to baseband interfaces. |
| DroidSpaces | Android virtualization and container compatibility patches. |
| NTSync | Fast Windows-compatible synchronization primitives; `/dev/ntsync` is usable by apps (mode 0666, `gpu_device` SELinux label, applied once ueventd creates the node). |
| FUSE-BPF | BPF-backed FUSE redirection and passthrough support. |
| BBRv3 | BBR and BBRv3 TCP congestion control, built in and selectable at runtime; the default is cubic. Each socket owns its BBRv3 state (a cloned socket never uses or frees its parent's), and the loss hook is dispatched by a congestion-control flag. |
| WireGuard | Built-in WireGuard VPN support. |
| AmneziaWG | Built-in AmneziaWG next to WireGuard: a WireGuard fork with junk packets, randomized headers and padding against deep packet inspection. Configure with `awg` and `awg-quick` from amneziawg-tools. |
| nftables | Built-in nf_tables (inet, IPv4, IPv6, ARP and netdev families; NAT, masquerade, redirect, conntrack, FIB, reject, socket, TPROXY, `nft_compat` for iptables-nft). `struct net` keeps the stock layout; the bridge family stays off because it would change it. |
| More TCP congestion control | BIC, Westwood and H-TCP, built in and selectable at runtime. |
| Advanced networking | IPSet, netfilter extras, IPv6 NAT and MASQUERADE, REJECT, TTL/hop-limit, MACVLAN, FQ, FQ-CoDel, CAKE, PIE and FQ-PIE. |
| USB serial | FTDI, CP210x, CH341 and CDC-ACM drivers built in: `/dev/ttyUSB*` and `/dev/ttyACM*` for root tools and containers. |
| USB drive and CD/DVD | The phone as USB drive or optical drive (configfs mass storage); a CD-ROM image over 2.2 GB is shown as a DVD instead of being cut. ISO9660, Joliet and UDF images can be mounted on the phone. |
| CIFS | SMB network filesystems with xattr and POSIX support. |
| NFSv4 client | NFS 4.0, 4.1 and 4.2 client built in (no NFS server, no NFSv2/v3); BakaSU lets the kernel bind the reserved source port the client needs. |
| Namespaces | User and DroidSpaces-required namespace support. Creating a user namespace requires CAP_SYS_ADMIN, so root container launchers keep working while unprivileged processes cannot create one. |
| OverlayFS | Layered filesystem support. |
| Unicode fix | Case-insensitive lookups handle characters with an empty decomposition, such as zero-width spaces. |
| BTF and tracing | BTF, kallsyms, kprobes, uprobes, and BPF events. |
| RCU lazy | Built-in lazy RCU callback batching support (`CONFIG_RCU_LAZY=y`). |
| ZRAM multi-compression | Built-in support for multiple ZRAM compression algorithms (`CONFIG_ZRAM_MULTI_COMP=y`). |
| MGLRU | Multi-generational LRU page reclaim, built in and enabled by default (`CONFIG_LRU_GEN=y`, `CONFIG_LRU_GEN_ENABLED=y`). |
| ARM64 optimizations | Memory prefetch and 16-byte clear-page alignment. |
| Full LTO | Full Clang LTO with ThinLTO disabled. |

Not enabled on either family because they would change KMI-visible structure layouts or symbol CRCs that stock vendor modules depend on: the nftables bridge family, IPVLAN (it requires L3 master devices), and fanotify.


## Build

Each kernel builds in two phases from a checkout of the commit to build, each phase in a bubblewrap sandbox with its own network namespace: `prepare` fetches every component and applies every patch, `compile` compiles, verifies and packages. Run both phases from the checkout with the same sandbox root:

```
GKI_SANDBOX_ROOT=<new directory> GKI_BUILD_OUTPUT_DIR=<directory> bash tools/run-gki-sandbox.sh prepare
GKI_SANDBOX_ROOT=<same directory> GKI_BUILD_OUTPUT_DIR=<directory> bash tools/run-gki-sandbox.sh compile
```

`tools/run-gki-sandbox.sh` builds 5.10 and `tools/run-gki-6.6-sandbox.sh` builds 6.6. The ZIP and its provenance land in `GKI_BUILD_OUTPUT_DIR`; the sandbox root is removed after `compile` or any failure.

| Variable | Kernel | Meaning |
|---|---|---|
| `GKI_SANDBOX_ROOT` | both | Required. Sandbox root kept from `prepare` to `compile`; must not exist before `prepare`. |
| `GKI_BUILD_OUTPUT_DIR` | both | Required. Where the ZIP and its provenance are written; an existing ZIP or provenance of the same name stops the build. |
| `GKI_KERNEL_CACHE_A12` | 5.10 | Kernel source cache (a directory with `common/Makefile`). |
| `GKI_CCACHE_DIR` | 5.10 | ccache directory. |
| `GKI_KERNEL_CACHE` | 6.6 | Kernel source cache (a repo checkout with `.repo`). |
| `GKI_BAZEL_CACHE` | 6.6 | Bazel disk cache. |

An unset optional variable uses the runner's default path set at the top of the wrapper. The host needs `bwrap`, `pasta`, `findmnt`, `git` and `python3` (and `ccache` for 5.10); every directory the wrapper binds must be on ext4 or xfs, and 6.6 needs 120 GiB free in the home file system and its pinned kernel.org LLVM 18.1.8 extracted in the cache the wrapper names (`tar -C ~/.cache/kernel-org-llvm-18.1.8 -xJf ~/.cache/kernel-org-llvm-18.1.8/llvm-18.1.8-x86_64.tar.xz`; checked against the pinned archive before `prepare`, which re-fetches a missing archive from cdn.kernel.org). `build-gki-6.6.sh` checks most of its further tools at the start, but not `rsync`; `build-gki.sh` checks only `clang`, `clang++`, `ld.lld`, `cmake`, `gcc`, `git`, `make`, `nproc` and `ccache`, and also needs `rsync`, `curl`, `patch` and `zip`.

## Tests

`python3 tests/test_pipeline.py` runs the offline tests; it needs `git`, `patch`, `tar` and a C compiler (`cc`). The sandbox network tests need `bwrap`, `pasta` and the runner's toolchain caches and are skipped elsewhere. Test scratch directories go to `$TMPDIR`, else `~/.cache`; the tests of `tests/test_pipeline.py` itself try `$XDG_CACHE_HOME` before `~/.cache`.

## License

Ivan Angelov's original contributions are licensed under [GPL-2.0-only](LICENSE). Third-party material keeps its original terms; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
