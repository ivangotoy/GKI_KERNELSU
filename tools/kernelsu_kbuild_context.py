#!/usr/bin/env python3
"""A12 Kbuild requirement: validate compilation, permit config-independent traversal.

Android 5.10 Makefile.clean includes obj- subdirectories without auto.conf.
Makefile.build loads auto.conf before Kbuild, for built-in and external modules.
Scope only the existing requirement to that caller, never to MAKECMDGOALS:
default builds and the build phase of mixed clean/config/build goals still fail.
The reviewed run701 upstream removed that policy; preserve its exact source.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import subprocess

REQUIREMENT = b'''ifneq ($(strip $(CONFIG_KPROBES)),y)
ifneq ($(strip $(CONFIG_KSU_SUSFS)),y)
$(error "KernelSU requires either CONFIG_KPROBES=y or CONFIG_KSU_SUSFS=y")
endif
endif
'''
GUARD = b'ifneq ($(filter scripts/Makefile.build %/Makefile.build,$(MAKEFILE_LIST)),)\n'
FIXED = GUARD + REQUIREMENT + b'endif\n'
EVIDENCE = 'kernelsu-kbuild-context.json'
# Reviewed pershoot/KernelSU-Next kernel/Kbuild blobs, before version substitutions.
ABSENT_POLICY_BLOBS = {
    'ed039d117c398999ef4f93f1477d2684152e41ff',  # d575262c1b40180a0f915544f42d8c4ab34b874b
    '06dd9962c74949854a8359ded7c9ccdc52564dd6',  # 8e5145bd65852590cb180e09f2a6a1519a728ec5
    '43fc4b2c4e376be55935de08d0886103bfbab796',  # 6929c16375c0bf71974bef3d79e48485a8d0d54a
}
SCRIPTS = ('scripts/Makefile.clean', 'scripts/Makefile.build', 'scripts/Makefile.lib',
           'scripts/Kbuild.include', 'scripts/kconfig/Makefile',
           'arch/arm64/include/asm/cacheflush.h')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def classify(raw: bytes) -> str:
    blob = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
    if blob in ABSENT_POLICY_BLOBS:
        return 'upstream-requirement-absent'
    # Accept precisely the reviewed top-level block or this already-fixed form.
    # Preserve the rest of the source, including version and feature flags.
    if raw.count(REQUIREMENT) != 1 or raw.count(b'$(error') != 1:
        raise ValueError('KernelSU requirement shape is missing or ambiguous')
    for prefix in (FIXED, REQUIREMENT):
        if raw.startswith(prefix + b'\nkernelsu-objs := core/init.o\n'):
            return 'upstream-fixed' if prefix == FIXED else 'adapted'
    raise ValueError('unknown KernelSU requirement shape')


def adapt(raw: bytes) -> bytes:
    return FIXED + raw[len(REQUIREMENT):] if classify(raw) == 'adapted' else raw


def upstream(root, commit):
    if not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('invalid KernelSU source commit')
    repo = root / 'kernel/KernelSU-Next'
    def git(*args):
        return subprocess.check_output(['git', '-C', str(repo), *args], timeout=30)
    if git('rev-parse', 'HEAD').decode().strip() != commit:
        raise ValueError('KernelSU source commit changed')
    return git('show', commit + ':kernel/Kbuild')


def substitute_version(raw, version, tag):
    if not re.fullmatch('[0-9]+', version) or not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+', tag):
        raise ValueError('invalid KernelSU version identity')
    versioned = raw
    for old, new in ((b'KSU_VERSION_FALLBACK := 1\n', f'KSU_VERSION_FALLBACK := {version}\n'.encode()),
                     (b'KSU_VERSION_TAG_FALLBACK := v0.0.1\n', f'KSU_VERSION_TAG_FALLBACK := {tag}\n'.encode())):
        if versioned.count(old) != 1:
            raise ValueError('unknown KernelSU version fallback shape')
        versioned = versioned.replace(old, new)
    return versioned


def expected(root, commit, version, tag):
    raw = upstream(root, commit)
    mode = classify(raw)
    versioned = substitute_version(raw, version, tag)
    integrated = substitute_version(adapt(raw), version, tag)
    record = dict(schema_version=1, kind='android12-kernelsu-kbuild-context',
                  commit=commit, path='kernel/Kbuild', upstream_sha256=sha(raw),
                  integrated_sha256=sha(integrated), version=version, tag=tag,
                  mode=mode,
                  requirement_context=('not-applicable' if mode == 'upstream-requirement-absent'
                                       else 'scripts/Makefile.build'))
    return versioned, integrated, record


def integrate(root, commit, version, tag):
    before, after, record = expected(root, commit, version, tag)
    path = root / 'kernel/KernelSU-Next/kernel/Kbuild'
    if path.is_symlink() or not path.is_file() or path.read_bytes() not in (before, after):
        raise ValueError('KernelSU Kbuild differs from pinned source and reviewed version/context adaptations')
    if path.read_bytes() != after:
        path.write_bytes(after)  # Preserve the existing file mode.
    (root / EVIDENCE).write_text(json.dumps(record, indent=2, sort_keys=True) + '\n')
    return record


def verify(root, commit, version, tag):
    _, after, record = expected(root, commit, version, tag)
    path = root / 'kernel/KernelSU-Next/kernel/Kbuild'
    if path.is_symlink() or path.read_bytes() != after:
        raise ValueError('KernelSU integrated Kbuild changed')
    if json.loads((root / EVIDENCE).read_text()) != record:
        raise ValueError('KernelSU Kbuild adaptation evidence changed')
    return record


def preflight(raw, common, scratch, *, source=None, version='1', tag='v0.0.1'):
    """Run clean recursion and real build/config parsing on minimal owned copies.

    No kernel tree is cleaned. No compile target runs: build/config parsing ends
    at an inert explicit target. The copied Kbuild has no Git repository, so its
    upstream version discovery cannot fetch or mutate the real source repository.
    """
    mode = classify(raw if source is None else source)
    if source is not None and raw != substitute_version(adapt(source), version, tag):
        raise ValueError('KernelSU preflight Kbuild differs from verified source adaptation')
    absent = mode == 'upstream-requirement-absent'
    try:
        from . import disk_storage as storage
    except ImportError:
        import disk_storage as storage
    storage.safe(scratch)
    storage.disk(scratch.parent)
    scratch.mkdir(mode=0o700)
    inputs = {}
    for name in SCRIPTS:
        content = (common / name).read_bytes()
        inputs[name] = sha(content)
        target = scratch / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    driver = b'obj-$(CONFIG_KSU) += kernelsu/\n'
    if (common / 'drivers/Makefile').read_bytes().count(driver) != 1:
        raise ValueError('unknown Android KernelSU driver traversal shape')
    target = scratch / 'drivers/kernelsu/Kbuild'
    target.parent.mkdir(parents=True)
    target.write_bytes(raw)
    sentinel = target.parent / 'run662-clean-sentinel'
    sentinel.write_bytes(b'owned clean-stage regression input\n')
    (scratch / 'drivers/Makefile').write_bytes(driver)
    (scratch / 'parse.mk').write_text('.PHONY: probe\nprobe: ; @:\n')
    inputs['drivers/kernelsu/Kbuild'] = sha(raw)
    checks = []
    # Do not inherit operator make goals, config values, or recursive make flags.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('CONFIG_', 'KBUILD_', 'KSU_'))
           and k not in ('MAKEFLAGS', 'MFLAGS', 'MAKEOVERRIDES', 'GNUMAKEFLAGS', 'MAKEFILES')}
    def run(label, kind, args, valid):
        makefile = 'scripts/kconfig/Makefile' if kind == 'config' else 'scripts/Makefile.' + kind
        command = ['make', '--no-print-directory', '-rR', '-f', makefile,
                   'srctree=.', 'objtree=.', 'SRCARCH=arm64', 'ARCH=arm64',
                   'CC=false', 'HOSTCC=false', 'clean=-f scripts/Makefile.clean obj',
                   'obj=drivers' if kind == 'clean' else 'obj=drivers/kernelsu', *args]
        if kind != 'clean':
            command += ['-f', 'parse.mk', 'probe']
        result = subprocess.run(command, cwd=scratch, env=env, capture_output=True, timeout=15)
        log = result.stdout + result.stderr
        (scratch / (label + '.log')).write_bytes(log)
        passed = result.returncode == 0 if valid else (
            result.returncode == 2 and b'KernelSU requires either' in result.stderr)
        checks.append(dict(name=label, command=command, exit_code=result.returncode,
                           log_sha256=sha(log), passed=passed))
        if not passed:
            raise ValueError(f'KernelSU {label} preflight failed: {log.decode(errors="replace")}')
    run('clean-no-config', 'clean', ['clean-files=run662-clean-sentinel'], True)
    if sentinel.exists():
        raise ValueError('KernelSU clean preflight did not remove its owned sentinel')
    for name in ('CONFIG_KPROBES', 'CONFIG_KSU_SUSFS'):
        run(name.lower(), 'build', [name + '=y'], True)
    run('build-no-config', 'build', [], absent)
    run('default-build-no-config', 'build', ['MAKECMDGOALS='], absent)
    for name, goals in (('mixed-clean', 'clean all'), ('mixed-mrproper', 'mrproper all'),
                        ('mixed-config', 'mrproper defconfig all')):
        run(name, 'build', ['MAKECMDGOALS=' + goals], absent)
    # The initial config caller is scripts/kconfig/Makefile; only parse it.
    # Its conf/host compiler recipes are deliberately never selected or run.
    for goal in ('defconfig', 'gki_defconfig', 'olddefconfig'):
        run(goal, 'config', ['MAKECMDGOALS=' + goal], True)
    if (scratch / '.config').exists() or (scratch / 'include/config/auto.conf').exists():
        raise ValueError('preflight unexpectedly generated configuration')
    return dict(compilation_performed=False, inputs=inputs, checks=checks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('adapt', 'verify', 'preflight'))
    parser.add_argument('root', type=pathlib.Path)
    parser.add_argument('commit')
    parser.add_argument('version')
    parser.add_argument('tag')
    args = parser.parse_args()
    if args.command == 'adapt':
        result = integrate(args.root, args.commit, args.version, args.tag)
    else:
        result = verify(args.root, args.commit, args.version, args.tag)
        if args.command == 'preflight':
            result = preflight((args.root / 'kernel/KernelSU-Next/kernel/Kbuild').read_bytes(),
                               args.root / 'kernel/common', args.root / 'kernelsu-kbuild-preflight',
                               source=upstream(args.root, args.commit), version=args.version, tag=args.tag)
            (args.root / 'kernelsu-kbuild-preflight.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
