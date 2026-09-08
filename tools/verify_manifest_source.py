#!/usr/bin/env python3
"""Read-only verification of pinned repo working sources before build overlays."""
import hashlib
import os
import pathlib
import re
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET


def relative(value):
    path = pathlib.PurePosixPath(value)
    if not value or path.is_absolute() or '..' in path.parts or str(path) != value:
        raise ValueError('unsafe manifest path')
    return pathlib.Path(value)


def contained(path, root):
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root):
        raise ValueError(f'source or Git metadata escapes source root: {path}')
    return resolved


def git(project, *args):
    return subprocess.check_output(['git', '--no-replace-objects', '--no-optional-locks', '-c', 'core.fsmonitor=false',
                                   '-C', str(project), *args])


def blob(path, mode, crlf=False):
    info = path.lstat()
    if mode == '120000':
        if not stat.S_ISLNK(info.st_mode):
            raise ValueError(f'expected tracked symlink: {path}')
        raw = os.fsencode(os.readlink(path))
        return hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
    if mode not in ('100644', '100755') or not stat.S_ISREG(info.st_mode):
        raise ValueError(f'unsupported tracked source type: {path}')
    if bool(info.st_mode & 0o111) != (mode == '100755'):
        raise ValueError(f'tracked source mode differs: {path}')
    if crlf:
        raw = path.read_bytes()
        normalized = raw.replace(b'\r\n', b'\n')
        if normalized.replace(b'\n', b'\r\n') != raw:
            raise ValueError(f'tracked CRLF checkout bytes differ: {path}')
        return hashlib.sha1(b'blob ' + str(len(normalized)).encode() + b'\0' + normalized).hexdigest()
    digest = hashlib.sha1(b'blob ' + str(info.st_size).encode() + b'\0')
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def verify_git_directory(metadata, root):
    metadata = contained(metadata, root)
    if metadata.is_file():
        raw = metadata.read_text().strip()
        if not raw.startswith('gitdir: '):
            raise ValueError('invalid gitdir file')
        metadata = contained(metadata.parent / raw.removeprefix('gitdir: '), root)
    common = metadata
    if (metadata / 'commondir').exists():
        pointer = contained(metadata / 'commondir', root)
        common = contained(metadata / pointer.read_text().strip(), root)
    if (metadata / 'gitdir').exists():
        pointer = contained(metadata / 'gitdir', root)
        contained(metadata / pointer.read_text().strip(), root)
    objects = contained(common / 'objects', root)
    pending, seen = [objects], set()
    while pending:
        obj = pending.pop()
        if obj in seen:
            continue
        seen.add(obj)
        alternate = obj / 'info/alternates'
        if alternate.exists():
            contained(alternate, root)
            pending.extend(contained(obj / line, root) for line in alternate.read_text().splitlines())


def verify_project_paths(project, root):
    verify_git_directory(project / '.git', root)
    if pathlib.Path(os.fsdecode(git(project, 'rev-parse', '--show-toplevel')).strip()).resolve() != project:
        raise ValueError('Git worktree does not match manifest project')
    if git(project, 'for-each-ref', '--format=%(refname)', 'refs/replace/'):
        raise ValueError('cached Git replacement refs rejected')


def verify(manifest, root, expected_count, safety_only=False):
    if root.is_symlink():
        raise ValueError('symlinked source root')
    root = root.resolve(strict=True)
    entries = list(ET.parse(manifest).getroot().iter('project'))
    projects = {relative(p.get('path') or p.get('name')): p for p in entries}
    if len(entries) != expected_count or len(projects) != expected_count:
        raise ValueError('manifest project count or paths mismatch')
    # Validate every metadata path before any source mismatch can request sync.
    metadata_root = root / '.repo'
    if metadata_root.exists() or metadata_root.is_symlink():
        contained(metadata_root, root)
        for name in ('manifests.git', 'manifests/.git', 'repo/.git'):
            path = metadata_root / name
            if path.exists() or path.is_symlink():
                verify_git_directory(path, root)
        for directory, dirs, files in os.walk(metadata_root, followlinks=False):
            # Linked worktree administration can live below project metadata.
            if 'HEAD' in files and ('objects' in dirs or 'commondir' in files):
                verify_git_directory(pathlib.Path(directory), root)
            for name in dirs + files:
                path = pathlib.Path(directory) / name
                if path.is_symlink():
                    contained(path, root)
                if name == 'alternates' and path.parent.name == 'info':
                    for line in path.read_text().splitlines():
                        contained(path.parent.parent / line, root)
    for rel in projects:
        project = root / rel
        for parent in (project, *project.parents):
            if parent == root:
                break
            if parent.exists() or parent.is_symlink():
                if contained(parent, root) != parent:
                    raise ValueError('symlinked manifest project path')
        if project.exists():
            verify_project_paths(project, root)
    if safety_only:
        return
    for rel, entry in projects.items():
        project = root / rel
        if contained(project, root) != project:
            raise ValueError(f'symlinked manifest project: {rel}')
        revision = entry.get('revision', '')
        if not re.fullmatch('[0-9a-f]{40}', revision) or git(project, 'rev-parse', 'HEAD').decode().strip() != revision:
            raise ValueError(f'resolved project checkout mismatch: {rel}')
        tracked = {}
        for record in git(project, 'ls-tree', '-rz', revision).split(b'\0'):
            if not record:
                continue
            identity, name = record.split(b'\t', 1)
            mode, kind, oid = identity.decode().split()
            if kind != 'blob':
                raise ValueError('manifest project contains an unowned gitlink')
            tracked[relative(os.fsdecode(name))] = (mode, oid)
        nested = {p.relative_to(rel) for p in projects if p != rel and p.is_relative_to(rel)}
        actual = set()
        for directory, dirs, files in os.walk(project, followlinks=False):
            base = pathlib.Path(directory).relative_to(project)
            for name in dirs[:]:
                path = base / name
                if path == pathlib.Path('.git') or path in nested:
                    dirs.remove(name)
                elif (project / path).is_symlink():
                    dirs.remove(name)
                    files.append(name)
            for name in files:
                path = base / name
                if path != pathlib.Path('.git'):
                    actual.add(path)
        if actual != set(tracked):
            unexpected = sorted(str(p) for p in actual - set(tracked))[:5]
            missing = sorted(str(p) for p in set(tracked) - actual)[:5]
            raise ValueError(f'working source file set differs: {rel}: unexpected={unexpected}, missing={missing}')
        for path, (mode, oid) in tracked.items():
            if blob(project / path, mode) != oid:
                # Explicit pinned Git EOL attributes legitimately materialize CRLF
                # working bytes from LF blobs (e.g. upstream lz4 VS projects).
                attrs = git(project, 'check-attr', f'--source={revision}', '-z',
                            'text', 'eol', '--', str(path)).split(b'\0')
                values = dict(zip(attrs[1::3], attrs[2::3]))
                if (mode == '120000' or values != {b'text': b'set', b'eol': b'crlf'}
                        or blob(project / path, mode, crlf=True) != oid):
                    raise ValueError(f'tracked source bytes differ: {rel / path}')
    # Repo-generated link/copy files are the only working files outside projects.
    generated = set()
    for rel, entry in projects.items():
        for child in entry:
            if child.tag not in ('linkfile', 'copyfile'):
                continue
            dest = relative(child.get('dest'))
            source = root / rel / relative(child.get('src'))
            contained(source, root)
            path = root / dest
            contained(path.parent, root)
            if child.tag == 'linkfile':
                if not path.is_symlink() or os.readlink(path) != os.path.relpath(source, path.parent):
                    raise ValueError(f'repo linkfile differs: {dest}')
            elif path.is_symlink() or path.read_bytes() != source.read_bytes():
                raise ValueError(f'repo copyfile differs: {dest}')
            generated.add(dest)
    actual = set()
    for directory, dirs, files in os.walk(root, followlinks=False):
        base = pathlib.Path(directory).relative_to(root)
        for name in dirs[:]:
            path = base / name
            if path in projects or path == pathlib.Path('.repo'):
                contained(root / path, root)
                dirs.remove(name)
            elif (root / path).is_symlink():
                dirs.remove(name)
                files.append(name)
        actual.update(base / name for name in files)
    if actual != generated:
        raise ValueError('unexpected source files outside manifest projects')


if __name__ == '__main__':
    try:
        verify(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), int(sys.argv[3]),
               safety_only=sys.argv[4:] == ["--safety-only"])
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f'ERROR: {error}')
