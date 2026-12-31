#!/usr/bin/env python3
"""Verify one built kernel Image against the build policy and write its inventory to --output.

Fails if the embedded config misses a required built-in feature, enables a
KMI-changing option, is not Full LTO, or if the Image does not carry the
expected kernel release, compiler, BakaSU version and SUSFS identity, or the
BakaSU dynamic manager code or the built-in fork manager signature, or, with
--build-epoch, a banner build timestamp other than that time.
"""
import argparse
import gzip
import hashlib
import json
import pathlib
import re
import sys

REQUIRED_Y = (
    "CONFIG_NOMOUNT", "CONFIG_KSU", "CONFIG_KSU_SUSFS", "CONFIG_KSU_SUSFS_OPEN_REDIRECT",
    "CONFIG_BBG", "CONFIG_USER_NS", "CONFIG_NTSYNC", "CONFIG_FUSE_FS", "CONFIG_BPF_SYSCALL",
    "CONFIG_FUSE_BPF", "CONFIG_TCP_CONG_BBR", "CONFIG_TCP_CONG_BBR3", "CONFIG_DEFAULT_CUBIC",
    "CONFIG_NET_SCH_FQ", "CONFIG_CIFS", "CONFIG_CIFS_XATTR", "CONFIG_WIREGUARD",
    "CONFIG_AMNEZIAWG", "CONFIG_MACVLAN", "CONFIG_NET_SCH_PIE", "CONFIG_NET_SCH_FQ_PIE",
    "CONFIG_NF_TABLES", "CONFIG_NF_TABLES_INET", "CONFIG_NF_TABLES_IPV4",
    "CONFIG_NF_TABLES_IPV6", "CONFIG_NF_TABLES_ARP", "CONFIG_NF_TABLES_NETDEV",
    "CONFIG_NFT_CT", "CONFIG_NFT_NAT", "CONFIG_NFT_MASQ", "CONFIG_NFT_REDIR",
    "CONFIG_NFT_REJECT", "CONFIG_NFT_COMPAT", "CONFIG_NFT_FIB_INET", "CONFIG_NFT_FIB_IPV4",
    "CONFIG_NFT_FIB_IPV6", "CONFIG_NFT_SOCKET", "CONFIG_NFT_TPROXY", "CONFIG_NFT_LOG",
    "CONFIG_NFT_LIMIT", "CONFIG_NFT_QUOTA", "CONFIG_NFT_HASH", "CONFIG_NFT_NUMGEN",
    "CONFIG_NFT_CONNLIMIT", "CONFIG_NFT_TUNNEL", "CONFIG_NFT_XFRM", "CONFIG_NFT_DUP_IPV4",
    "CONFIG_NFT_DUP_IPV6", "CONFIG_NFS_FS", "CONFIG_NFS_V4", "CONFIG_NFS_V4_1",
    "CONFIG_NFS_V4_2", "CONFIG_SUNRPC", "CONFIG_IP_NF_TARGET_REJECT",
    "CONFIG_IP6_NF_TARGET_REJECT", "CONFIG_PID_NS", "CONFIG_SYSVIPC", "CONFIG_POSIX_MQUEUE",
    "CONFIG_IPC_NS", "CONFIG_DEVTMPFS", "CONFIG_BINFMT_MISC", "CONFIG_DEBUG_INFO_BTF",
    "CONFIG_KALLSYMS", "CONFIG_KALLSYMS_ALL", "CONFIG_BPF_EVENTS", "CONFIG_KPROBE_EVENTS",
    "CONFIG_UPROBES", "CONFIG_UPROBE_EVENTS", "CONFIG_OVERLAY_FS", "CONFIG_TMPFS",
    "CONFIG_TMPFS_XATTR", "CONFIG_TMPFS_POSIX_ACL", "CONFIG_UNICODE", "CONFIG_LTO_CLANG",
    "CONFIG_LTO_CLANG_FULL", "CONFIG_CGROUPS", "CONFIG_CGROUP_SCHED", "CONFIG_FAIR_GROUP_SCHED",
    "CONFIG_ARM64_4K_PAGES", "CONFIG_IP6_NF_NAT",
    "CONFIG_IP6_NF_TARGET_MASQUERADE", "CONFIG_IP_SET", "CONFIG_IP_SET_HASH_IP",
    "CONFIG_IP_SET_HASH_NET", "CONFIG_NETFILTER_XT_MATCH_RECENT", "CONFIG_NETFILTER_XT_SET",
    "CONFIG_NETFILTER_XT_TARGET_LOG", "CONFIG_NETFILTER_XT_MATCH_ADDRTYPE",
    "CONFIG_USB_ACM", "CONFIG_USB_SERIAL", "CONFIG_USB_SERIAL_FTDI_SIO", "CONFIG_USB_SERIAL_CP210X",
    "CONFIG_USB_SERIAL_CH341", "CONFIG_USB_CONFIGFS_MASS_STORAGE", "CONFIG_ISO9660_FS", "CONFIG_JOLIET",
    "CONFIG_UDF_FS",
)
REQUIRED_OFF = (
    "CONFIG_LTO_NONE", "CONFIG_LTO_CLANG_THIN", "CONFIG_DEFAULT_BBR", "CONFIG_DEFAULT_BBR3", "CONFIG_CFS_BANDWIDTH",
    "CONFIG_CGROUP_PIDS", "CONFIG_NF_TABLES_BRIDGE", "CONFIG_NETFILTER_FAMILY_BRIDGE",
    "CONFIG_NET_L3_MASTER_DEV", "CONFIG_IPVLAN", "CONFIG_FANOTIFY", "CONFIG_ARM64_16K_PAGES",
    "CONFIG_ARM64_64K_PAGES", "CONFIG_KSU_MULTI_MANAGER_SUPPORT", "CONFIG_CDROM",
)
FAMILY_VALUES = {"android12-5.10": {}, "android15-6.6": {"CONFIG_LOCALVERSION": '"-4k"'}}
REQUIRED_VALUES = {'CONFIG_DEFAULT_TCP_CONG': '"cubic"'}
# Log strings of BakaSU feature/dynamic_manager.c. Without that object the kernel trusts only the
# built-in manager key and the fork manager registered by "ksud kernel dynamic-manager" is not crowned.
DYNAMIC_MANAGER_MARKERS = (b"KernelSU: dynamic manager updated: size=", b"KernelSU: dynamic_manager: copy_from_user failed")
# SHA-256 of the ivangotoy/BakaSU manager certificate, a built-in manager signature of BakaSU
# kernel/manager/apk_sign.c: the kernel crowns that manager at boot without ksud or a dynamic manager.
FORK_MANAGER_HASH = b"572983b8a1be2134c6768f6505109ebe45f0796d78004a700c6d321c41e0efc8"


def fail(message):
    raise SystemExit(f"ERROR: {message}")


def ikconfig(image: bytes) -> bytes:
    start = image.find(b"IKCFG_ST")
    end = image.find(b"IKCFG_ED", start + 8)
    if start < 0 or end < 0:
        fail("embedded IKCONFIG markers are missing")
    return gzip.decompress(image[start + 8:end])


def symbols(config: str) -> dict:
    values = {}
    for line in config.splitlines():
        if line.startswith("CONFIG_") and "=" in line:
            name, value = line.split("=", 1)
            values[name] = value
        elif line.startswith("# CONFIG_") and line.endswith(" is not set"):
            values[line[2:-11]] = "n"
    return values


def banner(image: bytes) -> str:
    found = {match.group(1) for match in re.finditer(rb"Linux version ([^\x00\n]{1,512})", image)
             if re.match(rb"^[0-9]+\.[0-9]+\.[0-9]+\S* \(", match.group(1))}
    if len(found) != 1:
        fail(f"kernel banner is absent or ambiguous: {len(found)}")
    return next(iter(found)).decode("ascii", "replace")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--family", required=True, choices=sorted(FAMILY_VALUES))
    parser.add_argument("--image", type=pathlib.Path, required=True)
    parser.add_argument("--kernel-release", required=True)
    parser.add_argument("--clang-version", required=True)
    parser.add_argument("--kernelsu-full-version", required=True)
    parser.add_argument("--susfs-version", required=True)
    parser.add_argument("--build-epoch", type=int)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()
    image = args.image.read_bytes()
    raw = ikconfig(image)
    values = symbols(raw.decode())
    required = REQUIRED_Y
    wrong = [f"{name}={values.get(name, 'absent')}" for name in required if values.get(name) != "y"]
    wrong += [f"{name}={values[name]}" for name in REQUIRED_OFF if values.get(name, "n") != "n"]
    wrong += [f"{name}={values.get(name, 'absent')}" for name, value in
              {**REQUIRED_VALUES, **FAMILY_VALUES[args.family]}.items() if values.get(name) != value]
    if wrong:
        fail("compiled config violates the build policy: " + ", ".join(wrong))
    text = banner(image)
    if text.split(" ", 1)[0] != args.kernel_release:
        fail(f"kernel release is {text.split(' ', 1)[0]}, expected {args.kernel_release}")
    if args.clang_version not in text:
        fail("target compiler identity is absent from the kernel banner")
    if args.build_epoch is not None:
        from datetime import datetime, timezone
        stamp = datetime.fromtimestamp(args.build_epoch, timezone.utc).strftime("%a %b %e %H:%M:%S UTC %Y")
        # Kleaf keeps date's space-padded day ("Dec  5"); the 5.10 build.sh banner collapses it ("Dec 1").
        if not " ".join(text.split()).endswith(" " + " ".join(stamp.split())):
            fail("kernel banner build timestamp mismatch")
    if args.kernelsu_full_version.encode() + b"\0" not in image:
        fail(f"BakaSU version {args.kernelsu_full_version} is absent from the Image")
    if not all(marker in image for marker in DYNAMIC_MANAGER_MARKERS):
        fail("BakaSU dynamic manager code is absent from the Image")
    susfs = {m.group(1).decode() for m in re.finditer(rb"SUSFS_BUILD_IDENTITY=([A-Za-z0-9][A-Za-z0-9._+-]{0,63})\x00", image)}
    if susfs != {args.susfs_version}:
        fail(f"SUSFS identity in the Image is {sorted(susfs)}, expected {args.susfs_version}")
    if b"\0" + FORK_MANAGER_HASH + b"\0" not in image:
        fail("the fork manager signature is not a built-in manager signature in the Image")
    inventory = {
        "image": {"sha256": hashlib.sha256(image).hexdigest(), "size": len(image)},
        "config_sha256": hashlib.sha256(raw).hexdigest(),
        "kernel_banner": text,
        "kernel_release": args.kernel_release,
        "kernelsu_full_version": args.kernelsu_full_version,
        "susfs_version": args.susfs_version,
        "verified_config": {name: values.get(name, "absent") for name in
                            (*required, *REQUIRED_OFF, *REQUIRED_VALUES, *FAMILY_VALUES[args.family])},
    }
    args.output.write_text(json.dumps(inventory, indent=2, sort_keys=True) + "\n")
    print(f"Image verified: {inventory['image']['sha256']} config {inventory['config_sha256']}")


if __name__ == "__main__":
    sys.exit(main())
