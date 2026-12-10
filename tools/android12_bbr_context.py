"""Keep 5.10's tcp_min_rcvbuf declaration in the context of the BBRv3 sysctl hunk.

5.10.272 declares tcp_min_rcvbuf between one_day_secs and the obsolete block,
where the kernel_patches BBRv3 patch expects a blank line. Add that line to the
hunk context; trees without the declaration use the patch unchanged. Anything
else fails like a patch reject.
"""
import argparse
import pathlib
import sys

OLD = (b' static int one_day_secs = 24 * 3600;\n+static u8 tcp_plb_max_rounds = 31;\n'
       b'+static int tcp_plb_max_cong_thresh = 256;\n \n /* obsolete */')
NEW = OLD.replace(b' \n /* obsolete */', b' \n static int tcp_min_rcvbuf = 4096;\n \n /* obsolete */')
LEGACY = b'static int one_day_secs = 24 * 3600;\n\n/* obsolete */'
DECLARED = b'static int one_day_secs = 24 * 3600;\n\nstatic int tcp_min_rcvbuf = 4096;\n\n/* obsolete */'
HEADER = b'@@ -49,10 +52,125 @@'


def adapt(patch, base):
    if base.count(LEGACY) == 1 and b'tcp_min_rcvbuf' not in base:
        return patch
    if base.count(DECLARED) != 1 or patch.count(OLD) != 1 or patch.count(HEADER) != 1:
        raise ValueError('BBRv3 sysctl context changed: neither the plain nor the tcp_min_rcvbuf form matches')
    return patch.replace(OLD, NEW, 1).replace(HEADER, b'@@ -49,12 +52,127 @@', 1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('patch', type=pathlib.Path)
    parser.add_argument('base', type=pathlib.Path)
    parser.add_argument('output', type=pathlib.Path)
    args = parser.parse_args()
    try:
        args.output.write_bytes(adapt(args.patch.read_bytes(), args.base.read_bytes()))
    except (ValueError, OSError) as error:
        sys.exit(f'ERROR: {error}')
