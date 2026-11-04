#!/usr/bin/env python3
"""Apply the pinned Wild BakaSU setup and freeze its upstream Git identity."""
from __future__ import annotations

import argparse
import hashlib
import re
import os
from pathlib import Path

COMMIT = "9097b1a1c6c889756201bbc5713a84a9b23f7908"
WILD_COMMIT = "eec08a4e4256b5eb7c5c4079018d83861011ed4f"
COMMIT_COUNT = 4524
VERSION_OFFSET = 30700
TAG = "v4.2.0-rc3"
TAG_COMMIT = "239e1e8871b8fcd51a6e5b3002e0ba522fdd99fb"
SOURCE_SHA256 = (
    "6822b3a77638f4be62a76dc9a7b29f5996d51150738faf8991889cdf4149c7f5",
    "25eb93fe03d155f5cb19f1de8a4e291d88f0016ff0f7e53b558f63fae1a9e2a7",
)


IMMUTABLE = {
    "kernel/runtime/ksud_integration.c": "15213ebd26c0086ee9f475fcd3908bfbc99b1817cc1f2711e292f895ab416893",
    "kernel/runtime/ksud.h": "5707e75ec2c61c4b156d9c83c57fe2c7a4bf5ed890fe94a476cad21570469942",
    "kernel/feature/selinux_hide.c": "510387d7f9d473109f256bf4b52fe4fb15d651e96ce235fa228db918bc68192e",
}

SOURCE_PATHS = ('kernel/Kbuild', 'kernel/tools/susfs_compat.mk', *IMMUTABLE,
                'kernel/selinux/rules.c', 'kernel/include/ksu.h')


def source_paths(hashes):
    try:
        from . import android12_bakasu_source as a12
    except ImportError:
        import android12_bakasu_source as a12
    if hashes == a12.HASHES:
        return tuple(a12.HASHES)
    if set(hashes) != set(SOURCE_PATHS) or hashes.get('kernel/Kbuild') == a12.HASHES['kernel/Kbuild']:
        raise ValueError('candidate source file set changed')
    return SOURCE_PATHS


def validate_closure(source):
    paths = source_paths(source['hashes'])
    if set(source['files']) != set(paths):
        raise ValueError('candidate source file set changed')
    for name in paths:
        source_file(source, name)
    if len(paths) > len(SOURCE_PATHS):
        try:
            from .android12_bakasu_source import validate
        except ImportError:
            from android12_bakasu_source import validate
        validate(source)
    return paths


def validate_identity(identity):
    """Validate caller-supplied Git metadata; ancestry remains the producer's job."""
    if (not isinstance(identity, dict)
            or set(identity) != {'commit', 'commit_count', 'tag', 'tag_commit'}
            or any(not isinstance(identity[k], str) or not re.fullmatch(r'[0-9a-f]{40}', identity[k])
                   or identity[k] == '0' * 40 for k in ('commit', 'tag_commit'))
            or type(identity['commit_count']) is not int or identity['commit_count'] <= 0
            or not isinstance(identity['tag'], str)
            or not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.]+)?', identity['tag'])):
        raise ValueError('invalid BakaSU candidate identity')
    return dict(identity)


def candidate(checkout, identity, hashes, *, modes=None):
    """Bind exact supplied files to metadata and check the supported source ABI.

    Hashes must come from the producer's authenticated source record. This does
    not establish Git ancestry, tag reachability, or approval to build/release.
    """
    identity = validate_identity(identity)
    paths = source_paths(hashes)
    if len(paths) > len(SOURCE_PATHS):
        try:
            from .android12_bakasu_source import check_modes
        except ImportError:
            from android12_bakasu_source import check_modes
        check_modes(Path(checkout), modes)
    if identity['commit'] == COMMIT:
        historical = dict(zip(SOURCE_PATHS[:2], SOURCE_SHA256), **IMMUTABLE)
        if (identity != dict(commit=COMMIT, commit_count=COMMIT_COUNT, tag=TAG, tag_commit=TAG_COMMIT)
                or any(hashes[name] != digest for name, digest in historical.items())):
            raise ValueError('historical BakaSU identity/source changed')
    files = {}
    for name in paths:
        path = Path(checkout) / name
        if name == 'kernel/include/uapi' and len(paths) > len(SOURCE_PATHS):
            if not path.is_symlink():
                raise ValueError('candidate UAPI link changed')
            raw = os.fsencode(os.readlink(path))
        elif path.is_symlink() or not path.is_file():
            raise ValueError('candidate source must be regular: ' + name)
        else:
            raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != hashes[name]:
            raise ValueError('candidate source hash changed: ' + name)
        files[name] = raw.decode('utf-8')
    try:
        from . import selinux_hide_compat, susfs_read_context
    except ImportError:
        import selinux_hide_compat, susfs_read_context
    selinux_hide_compat.validate_candidate(files)
    susfs_read_context.validate_signature(files['kernel/runtime/ksud_integration.c'].encode(),
                                          files['kernel/runtime/ksud.h'].encode())
    proof = {'identity': identity, 'hashes': dict(hashes), 'files': files}
    if modes is not None:
        proof['modes'] = dict(modes)
    transform(files[SOURCE_PATHS[0]], files[SOURCE_PATHS[1]], source=proof)
    return proof


def source_file(source, name):
    validate_identity(source['identity'])
    raw = source['files'][name]
    if hashlib.sha256(raw.encode()).hexdigest() != source['hashes'][name]:
        raise ValueError('candidate source proof changed: ' + name)
    return raw


def verify_immutable(checkout):
    for relative, digest in IMMUTABLE.items():
        path = checkout / relative
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"immutable BakaSU source changed: {relative}")


def verify(checkout, *, source=None, family=None):
    import json
    # Every downstream evidence reader must reprove a staged pair, including
    # callers that explicitly pass the family. A staged
    # A15 integration has an exact read/SELinux record; validate it before
    # selecting the derived oracle. Candidate generation has no such record.
    evidence = checkout.parent.parent / 'susfs-read-context.json'
    if family in (None, 'android15') and source is not None and evidence.exists():
        record = json.loads(evidence.read_text())
        if record.get('kind') == 'android15-susfs-read-signature':
            try:
                from .susfs_read_context import verify as verify_read
            except ImportError:
                from susfs_read_context import verify as verify_read
            verify_read(checkout.parent.parent, record['susfs_commit'], record['common_commit'],
                        record['kernelsu_commit'], source=source, family='android15')
            family = 'android15'
    if source is not None:
        validate_closure(source)
        if len(source['files']) > len(SOURCE_PATHS):
            try:
                from .android12_bakasu_source import verify_local
            except ImportError:
                from android12_bakasu_source import verify_local
            verify_local(checkout, source, integrated=family in ('android12', 'android15'), family=family)
        record = {}
        originals = [source_file(source, name) for name in SOURCE_PATHS[:2]]
        # Revalidate the complete proof, including compatibility, before using it.
        try:
            from .selinux_hide_compat import validate_candidate
            from .susfs_read_context import validate_signature
        except ImportError:
            from selinux_hide_compat import validate_candidate
            from susfs_read_context import validate_signature
        files = {name: source_file(source, name) for name in SOURCE_PATHS}
        validate_candidate(files)
        validate_signature(files['kernel/runtime/ksud_integration.c'].encode(),
                           files['kernel/runtime/ksud.h'].encode())
        transformed = transform(*originals, source=source)
        for name in SOURCE_PATHS:
            before = files[name]
            after = transformed[SOURCE_PATHS.index(name)] if name in SOURCE_PATHS[:2] else before
            if family == 'android12' and name == 'kernel/feature/selinux_hide.c' and validate_candidate(files) != 'historical':
                try:
                    from .selinux_hide_compat import WRAPPERS
                except ImportError:
                    from selinux_hide_compat import WRAPPERS
                after += WRAPPERS
            if family == 'android15' and name == 'kernel/feature/selinux_hide.c' and validate_candidate(files) != 'historical':
                try:
                    from .selinux_hide_compat import android15_producer
                except ImportError:
                    from selinux_hide_compat import android15_producer
                after = android15_producer(source)
            path = checkout / name
            if path.is_symlink() or path.read_bytes() != after.encode():
                raise ValueError('candidate transformed source changed: ' + name)
            if name in SOURCE_PATHS[:2]:
                record[name] = dict(before_sha256=hashlib.sha256(before.encode()).hexdigest(),
                                    after_sha256=hashlib.sha256(after.encode()).hexdigest())
        if len(source['files']) > len(SOURCE_PATHS):
            record['upstream_source_sha256'] = dict(source['hashes'])
            record['upstream_source_modes'] = dict(source['modes'])
        return record
    verify_immutable(checkout)
    record = json.loads((Path(__file__).resolve().parents[1] /
                         "reproducibility/android15-6.6-bakasu.json").read_text())["source_transformation"]
    for relative, hashes in record.items():
        path = checkout / relative
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != hashes["after_sha256"]:
            raise ValueError(f"transformed BakaSU source changed: {relative}")
    return record


def transform(kbuild: str, compat: str, *, source=None) -> tuple[str, str]:
    """Retain hook checks and detection; change only Wild guards and Git identity.

    The commit count comes from the pinned GitHub commits API last-page count.
    The tag is an ancestor (compare API: ahead=53, behind=0). Local integration
    edits are recorded separately; they are not a different upstream version.
    """
    selected = (dict(commit=COMMIT, commit_count=COMMIT_COUNT, tag=TAG, tag_commit=TAG_COMMIT)
                if source is None else validate_identity(source['identity']))
    expected = SOURCE_SHA256 if source is None else tuple(
        hashlib.sha256(source_file(source, name).encode()).hexdigest() for name in SOURCE_PATHS[:2])
    if tuple(hashlib.sha256(text.encode()).hexdigest() for text in (kbuild, compat)) != expected:
        raise ValueError("pinned BakaSU source bytes changed")
    guard = "$(error You should use $(REPO_NAME) as a git submodule instead of copying code directly)"
    start = '$(shell cd $(KSU_SRC); [ -f ../.git/shallow ] && $(GIT_BIN) fetch --unshallow)\n'
    end = "# call subst to process placeholders\n"
    tail = (
        "$(info -- $(REPO_NAME): susfs has NOT update with latest KernelSU source)\n"
        "$(info -- $(REPO_NAME): Please wait simonpunk update)\n"
        "$(error Please wait susfs update.)"
    )
    if (kbuild.count(guard) != 1 or kbuild.count(start) != 1
            or kbuild.count(end) != 1 or not (
                compat.endswith(tail) and compat.count(tail) == 1
                or source is not None
                and hashlib.sha256(compat.encode()).hexdigest() ==
                "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e")):
        raise ValueError("pinned BakaSU source transformation context changed")
    first, last = kbuild.index(start), kbuild.index(end)
    if first >= last:
        raise ValueError("BakaSU identity block order changed")
    if source is not None:
        for line in (
            'KSU_LOCAL_VERSION := $(shell cd $(KSU_SRC); $(GIT_BIN) rev-list --count HEAD)',
            'KSU_VERSION := $(shell expr 30000 + $(KSU_LOCAL_VERSION) + 700)',
            'KSU_VERSION_FULL := $(subst %COMMIT_SHA%,$(KSU_COMMIT_SHA),$(KSU_VERSION_FULL))',
        ):
            if kbuild.splitlines().count(line) != 1:
                raise ValueError('unsupported candidate Kbuild identity shape')
    identity = (
        "# Pinned upstream identity; no build-time Git/network access.\n"
        f"KSU_LOCAL_VERSION := {selected['commit_count']}\n"
        "KSU_VERSION := $(shell expr 30000 + $(KSU_LOCAL_VERSION) + 700)\n"
        f"KSU_TAG_NAME := {selected['tag']}\n"
        f"KSU_COMMIT_SHA := {selected['commit'][:8]}\n"
        "KSU_BRANCH_NAME :=\n\n"
    )
    result = kbuild[:first] + identity + kbuild[last:]
    result = result.replace(guard, guard.replace("$(error ", "$(warning "), 1)
    return result, compat[:-len(tail)] if compat.endswith(tail) else compat


def apply(checkout: Path, *, source=None) -> dict:
    if source is None:
        verify_immutable(checkout)
    else:
        source = candidate(checkout, source['identity'], source['hashes'], modes=source.get('modes'))
    paths = (checkout / "kernel/Kbuild", checkout / "kernel/tools/susfs_compat.mk")
    originals = tuple(path.read_text() for path in paths)
    transformed = transform(*originals, source=source)
    evidence = {}
    for path, before, after in zip(paths, originals, transformed):
        evidence[str(path.relative_to(checkout))] = {
            "before_sha256": hashlib.sha256(before.encode()).hexdigest(),
            "after_sha256": hashlib.sha256(after.encode()).hexdigest(),
        }
        path.write_text(after)
    if source is not None and len(source['files']) > len(SOURCE_PATHS):
        evidence['upstream_source_sha256'] = dict(source['hashes'])
        evidence['upstream_source_modes'] = dict(source['modes'])
    return evidence


if __name__ == "__main__":
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--family", choices=("android12", "android15"), required=True)
    args = parser.parse_args()
    import bakasu_contract
    source = bakasu_contract.selected_source(args.workspace, args.family)
    print(json.dumps(verify(args.checkout, source=source, family=args.family) if args.verify else apply(args.checkout, source=source), sort_keys=True))
