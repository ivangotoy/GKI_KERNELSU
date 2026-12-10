"""Exact boot-confirmed ZyC18 compiler identity and verified Kleaf overlay."""
import argparse
import hashlib
import os
import pathlib
import subprocess
import sys
import tarfile
import time

EXPECTED = {
    "name": "zyc-clang-18.0.0git-20240124",
    "selection": "frozen-overlay-at-common-clang-r510928-path",
    "source_repository_commit": "c6c5bc40dbcf6ecd98a0dc530aa774035e37b40b",
    "llvm_commit": "3dea0aa8f4607888d0c32cd7a691d8090b1b73c7",
    "asset_sha256": "e81dce66254ec21b8d7fbbaea7d323a056f6ddee2790d629a22a819acad93e63",
    "clang_sha256": "b5503efa7d5a738eb95af3a60bfd59b580eb1a5324d721f8e064c40d11783697",
    "lld_sha256": "744f3e46fe02a0ff882d9a69f1b20d67ee2d217df38070f018dd7b7c9d23d0b2",
    "clang_version": "ZyC clang version 18.0.0git (https://github.com/llvm/llvm-project 3dea0aa8f4607888d0c32cd7a691d8090b1b73c7)",
    "lld_version": "LLD 18.0.0 (compatible with GNU linkers)"
}
CACHE = pathlib.Path('/home/gki/.cache/zyc-clang-18.0.0git-20240124/extracted')
ARCHIVE = CACHE.parent / 'Clang-18.0.0git-20240124.tar.gz'
ARCHIVE_URL = 'https://github.com/ZyCromerZ/Clang/releases/download/18.0.0git-20240124-release/Clang-18.0.0git-20240124.tar.gz'
FETCH_ATTEMPTS = 5


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify_payload(root):
    if not root.is_absolute() or root.is_symlink() or not root.is_dir() or root.resolve() != root:
        raise ValueError('unsafe ZyC18 root')
    for path in root.rglob('*'):
        if path.is_symlink():
            try: path.resolve(strict=True).relative_to(root)
            except (ValueError, OSError): raise ValueError('ZyC18 link escapes payload: ' + str(path)) from None
    for name, key in (('clang', 'clang'), ('ld.lld', 'lld')):
        path = root/'bin'/name
        if not path.is_file() or not os.access(path, os.X_OK) or digest(path) != EXPECTED[key + '_sha256']:
            raise ValueError('ZyC18 executable identity mismatch: ' + name)
        if subprocess.check_output([str(path), '--version'], text=True).splitlines()[0] != EXPECTED[key + '_version']:
            raise ValueError('ZyC18 executable version mismatch: ' + name)


def fetch_archive(archive=ARCHIVE):
    """Re-fetch a missing archive from its release URL; keep it only if the checksum matches."""
    import http.client
    import urllib.request
    part = archive.with_name(archive.name + '.part')
    # A dropped or truncated download is retried like the build scripts' network calls; each attempt
    # starts over. A body cut short usually arrives as short data with no error, so it shows up only as
    # a checksum mismatch; HTTPException (e.g. IncompleteRead) is not an OSError.
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        part.unlink(missing_ok=True)
        try:
            with urllib.request.urlopen(ARCHIVE_URL, timeout=120) as response, part.open('wb') as stream:
                for block in iter(lambda: response.read(1 << 20), b''):
                    stream.write(block)
        except (OSError, http.client.HTTPException) as error:
            failure = error
        else:
            if digest(part) == EXPECTED['asset_sha256']:
                part.rename(archive)
                return
            failure = ValueError('re-fetched ZyC18 archive checksum mismatch')
        part.unlink(missing_ok=True)
        if attempt == FETCH_ATTEMPTS:
            raise failure
        time.sleep(5 * attempt)


def verify_cache(root=CACHE, archive=ARCHIVE):
    if not archive.exists() and not archive.is_symlink():
        fetch_archive(archive)
    if archive.is_symlink() or digest(archive) != EXPECTED['asset_sha256']:
        raise ValueError('ZyC18 pinned archive mismatch')
    verify_payload(root)
    # Verify support files as well as executables against the authenticated
    # archive. Extra local files cannot enter the build through the overlay.
    seen = set()
    with tarfile.open(archive, 'r:gz') as source:
        for member in source:
            name = pathlib.PurePosixPath(member.name)
            if name.is_absolute() or '..' in name.parts:
                raise ValueError('unsafe ZyC18 archive path')
            path = root/name
            if member.isdir(): continue
            seen.add(str(name))
            if member.issym():
                valid = path.is_symlink() and os.readlink(path) == member.linkname
            elif member.isfile() or member.islnk():
                valid = (not path.is_symlink() and path.is_file() and
                         digest(path) == hashlib.file_digest(source.extractfile(member), 'sha256').hexdigest()
                         and path.stat().st_mode & 0o111 == member.mode & 0o111
                         and not path.stat().st_mode & 0o7022)
            else:
                valid = False
            if not valid: raise ValueError('ZyC18 cached archive member changed: ' + str(name))
    actual = {str(p.relative_to(root)) for p in root.rglob('*') if p.is_file() or p.is_symlink()}
    if actual != seen: raise ValueError('ZyC18 cached payload inventory changed')


def overlay(root, destination):
    verify_payload(root)
    metadata = destination/'BUILD.bazel'
    if destination.is_symlink() or not destination.is_dir() or metadata.is_symlink() or not metadata.is_file():
        raise ValueError('unsafe Kleaf toolchain destination')
    # The archive contains no Kleaf metadata or build Python paths. Preserve
    # BUILD.bazel and Python support while replacing compiler/library files.
    if (root/'BUILD.bazel').exists() or any(
            p.name.startswith('python') for folder in ('bin', 'lib') for p in (root/folder).iterdir()):
        raise ValueError('unexpected metadata/Python in ZyC18 overlay')
    saved = digest(metadata)
    subprocess.run(['cp', '-a', '--remove-destination', str(root) + '/.', str(destination) + '/'], check=True)
    if digest(metadata) != saved: raise ValueError('ZyC18 overlay changed Kleaf metadata')
    # Existing manifest Python links may intentionally point outside this LLVM
    # directory; only the imported compiler payload links must stay contained.
    for name, key in (('clang', 'clang'), ('ld.lld', 'lld')):
        tool = destination/'bin'/name
        tool.resolve(strict=True).relative_to(destination.resolve())
        if digest(tool) != EXPECTED[key + '_sha256']:
            raise ValueError('staged ZyC18 executable mismatch')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('verify-cache', 'overlay'))
    parser.add_argument('root', type=pathlib.Path, nargs='?', default=CACHE)
    parser.add_argument('destination', type=pathlib.Path, nargs='?')
    args = parser.parse_args()
    if args.command == 'overlay' and args.destination is None: parser.error('overlay requires destination')
    try:
        if args.command == 'verify-cache': verify_cache(args.root)
        else: overlay(args.root, args.destination)
    except (ValueError, OSError, subprocess.CalledProcessError, tarfile.TarError) as error:
        sys.exit(f'ERROR: {error}')
