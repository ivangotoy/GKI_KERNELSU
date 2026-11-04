"""Preserve the 5.10.272 receive-buffer declaration in the pinned BBR patch context."""
import argparse
import hashlib
import pathlib

RELATIVE = 'net/ipv4/sysctl_net_ipv4.c'
PATCH_SHA = 'f2989221fef193b43d665ec8fe96a4093ec3482e46f1154d62c2c3c5204846bb'
BASE_SHA = 'e3068ff148cb40122d232bad5d2bd76bb28e88d6a7d9ea4428d697d8dc6248de'


def adapt(patch, base):
    if hashlib.sha256(patch).hexdigest() != PATCH_SHA:
        raise ValueError('unsupported Android12 BBR patch identity')
    old = b' static int one_day_secs = 24 * 3600;\n+static u8 tcp_plb_max_rounds = 31;\n+static int tcp_plb_max_cong_thresh = 256;\n \n /* obsolete */'
    new = old.replace(b' \n /* obsolete */', b' \n static int tcp_min_rcvbuf = 4096;\n \n /* obsolete */')
    legacy = b'static int one_day_secs = 24 * 3600;\n\n/* obsolete */'
    if base.count(legacy) == 1 and b'tcp_min_rcvbuf' not in base:
        return patch
    if hashlib.sha256(base).hexdigest() != BASE_SHA or patch.count(old) != 1:
        raise ValueError('unsupported Android12 BBR sysctl context')
    header = b'@@ -49,10 +52,125 @@'
    if patch.count(header) != 1:
        raise ValueError('unsupported Android12 BBR hunk')
    return patch.replace(old, new, 1).replace(header, b'@@ -49,12 +52,127 @@', 1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('patch', type=pathlib.Path)
    parser.add_argument('base', type=pathlib.Path)
    parser.add_argument('output', type=pathlib.Path)
    args = parser.parse_args()
    args.output.write_bytes(adapt(args.patch.read_bytes(), args.base.read_bytes()))
