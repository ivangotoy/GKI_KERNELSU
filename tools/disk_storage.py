"""Validate normalized paths and physical disk storage."""
import os
import re
import subprocess

def safe(path):
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('evidence path must be absolute and normalized')
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError('symlinked evidence path rejected')


def disk(path):
    safe(path)
    fs, source = subprocess.check_output(
        ['findmnt', '-n', '-o', 'FSTYPE,SOURCE', '--target', str(path)], text=True).split()
    source = os.path.realpath(source.split('[')[0])
    if fs not in ('ext4', 'xfs') or not re.fullmatch(
            r'/dev/(nvme[0-9]+n[0-9]+p[0-9]+|sd[a-z]+[0-9]+|vd[a-z]+[0-9]+|mmcblk[0-9]+p[0-9]+)', source):
        raise ValueError('GKI requires verified physical disk storage')
