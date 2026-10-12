"""Verified disk scratch for unit-test entry points and their child commands."""
import os
import pathlib
import sys
import stat
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from tools import disk_storage as storage



def directory(value):
    path = pathlib.Path(value)
    if not value or not path.is_absolute() or path.parts[1:2] in (('tmp',), ('dev',)):
        raise ValueError('unsafe test scratch path')
    storage.safe(path)
    ancestor = path
    while not ancestor.exists():
        ancestor = ancestor.parent
    storage.disk(ancestor)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("unsafe test scratch ownership or write permissions")
    return path


def configure():
    try:
        root = directory(os.environ['TMPDIR'])
        # Validate every explicit override, including ones a particular test does not consume.
        selected = {name: directory(os.environ.get(name, str(default))) for name, default in (
            ('TMP', root), ('TEMP', root), ('GKI_TEST_DISK_ROOT', root),
            ('GKI_TEST_TMPDIR', root), ('PYTHONPYCACHEPREFIX', root / 'pycache'))}
        os.environ['TMPDIR'] = str(root)
        os.environ.update({name: str(path) for name, path in selected.items()})
        tempfile.tempdir = str(root)
        sys.pycache_prefix = str(selected['PYTHONPYCACHEPREFIX'])
        return root
    except (ValueError, OSError) as error:
        raise ValueError('test scratch must be owned, private, and verified disk storage') from error


ROOT = configure()
