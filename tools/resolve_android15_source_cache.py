#!/usr/bin/env python3
"""Resolve an existing Android15/6.6 source cache without changing it."""
import argparse
import os
import pathlib
import re
import subprocess
import xml.etree.ElementTree as ET


def disk(path):
    fs = subprocess.check_output(
        ['findmnt', '-n', '-o', 'FSTYPE', '--target', str(path)], text=True).strip()
    if fs not in ('ext4', 'xfs'):
        raise ValueError('source cache must be on ext4 or xfs')


def safe_path(path, directory=False):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError('source cache path must be absolute and free of symlinks')
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError('source cache path must be owned and not writable by others')
    if directory:
        if not path.is_dir():
            raise ValueError('source cache directory missing')
    elif not path.is_file() or info.st_size > 1024 * 1024:
        raise ValueError('source cache metadata must be a bounded regular file')


def validate(cache):
    safe_path(cache, directory=True)
    disk(cache)
    for name in ('.repo', '.repo/manifests', 'common'):
        safe_path(cache / name, directory=True)
    manifest = cache / '.repo/manifests/default.xml'
    makefile = cache / 'common/Makefile'
    safe_path(manifest)
    safe_path(makefile)
    tree = ET.parse(manifest).getroot()
    common = [p for p in tree.findall('project')
              if p.get('name') == 'kernel/common' or p.get('path') == 'common']
    if (tree.tag != 'manifest' or tree.findall('include') or len(common) != 1
            or common[0].get('name') != 'kernel/common' or common[0].get('path') != 'common'):
        raise ValueError('source cache needs an unambiguous kernel/common manifest')
    refs = [common[0].get(key) for key in ('revision', 'upstream', 'dest-branch')
            if common[0].get(key) and not re.fullmatch(r'[0-9a-f]{40}', common[0].get(key))]
    if not refs or any(not re.fullmatch(r'(?:refs/heads/)?android15-6\.6(?:-[\w.-]+)?', ref)
                       for ref in refs):
        raise ValueError('source cache manifest is not Android15/6.6')
    text = makefile.read_text()
    for key, value in (('VERSION', '6'), ('PATCHLEVEL', '6')):
        if re.findall(rf'^{key}\s*=\s*(\d+)\s*$', text, re.M) != [value]:
            raise ValueError('source cache kernel is not 6.6')
    return cache


def resolve(cache_root, override=None):
    if override:
        return validate(pathlib.Path(override))
    default = cache_root / 'kernel-6.6'
    if default.exists() or default.is_symlink():
        return validate(default)
    safe_path(cache_root, directory=True)
    disk(cache_root)
    matches = []
    # Only immediate, generically named cache roots and their known kernel child.
    # Reject mount crossings before looking inside a candidate; never scan HOME.
    candidates = sorted(cache_root.glob('gki-kernel-cache*'))
    if len(candidates) > 128:
        raise ValueError('too many source cache candidates; set GKI_KERNEL_CACHE_DIR')
    for parent in candidates:
        if parent.is_symlink() or parent.stat().st_dev != cache_root.stat().st_dev:
            continue
        for candidate in (parent, parent / 'kernel'):
            try:
                if candidate.stat().st_dev != cache_root.stat().st_dev:
                    continue
                matches.append(validate(candidate))
            except (OSError, ValueError, ET.ParseError, subprocess.CalledProcessError):
                continue
    if len(matches) != 1:
        raise ValueError('expected one suitable Android15/6.6 source cache; '
                         f'found {len(matches)}; provision the generic default or set GKI_KERNEL_CACHE_DIR')
    return matches[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache-root', type=pathlib.Path, default=pathlib.Path(os.environ.get('XDG_CACHE_HOME', str(pathlib.Path.home() / '.cache'))) / 'gki')
    args = parser.parse_args()
    try:
        print(resolve(args.cache_root, os.environ.get('GKI_KERNEL_CACHE_DIR')))
    except (OSError, ValueError, ET.ParseError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'ERROR: {error}\n')


if __name__ == '__main__':
    main()
