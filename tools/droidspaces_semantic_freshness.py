#!/usr/bin/env python3
"""Bounded forward freshness of Android15's pinned DroidSpaces inputs."""
import argparse
import json
import os
import pathlib
import tempfile

try:
    from . import refresh_source_contract as source
    from . import disk_storage as storage
except ImportError:
    import refresh_source_contract as source
    import disk_storage as storage

git = source.git
gki = source.gki
URL = 'https://github.com/ravindu644/Droidspaces-OSS.git'
REF = 'refs/heads/main'


def pinned_contract(workspace):
    data = json.loads((workspace / '.github/config/android15-6.6.json').read_text())
    pin = data['dependencies']['droidspaces']
    contract = data['droidspaces_contract']
    if (not isinstance(pin, str) or git.HEX40.fullmatch(pin) is None
            or contract['source_commit'] != pin or contract['kmi_patch'] != gki.EXPECTED_PATCH):
        raise source.ContractError('DroidSpaces pinned profile binding is malformed')
    gki.validate_document_identity(contract['document'])
    gki.reviewed_document_projection(contract['config_groups'])
    return pin, contract


def assert_current(repository, live, workspace):
    pin, contract = pinned_contract(workspace)
    if not git.forward_relation(repository, pin, live):
        raise source.ContractError('DroidSpaces rewrite is not a forward advance')
    snapshots = []
    for commit in (pin, live):
        try:
            snapshots.append(source.droidspaces_snapshot(repository, commit))
        except (source.ContractError, git.SemanticFreshnessError) as error:
            raise source.ContractError(f'DroidSpaces consumed input proof failed: {error}') from error
    old, new = snapshots
    path = gki.EXPECTED_DOCUMENT['path']
    if (old['document']['sha256'] != contract['document']['sha256']
            or old['projection'] != gki.reviewed_document_projection(contract['config_groups'])):
        raise source.ContractError(f'DroidSpaces pinned profile/source binding differs: {path}')
    if (old['projection'] != new['projection']
            or old['document']['mode'] != new['document']['mode']):
        raise source.ContractError(f'DroidSpaces consumed projection/mode changed: {path}')
    path = gki.EXPECTED_PATCH['path']
    if any(old['kmi_patch'][key] != new['kmi_patch'][key] for key in ('mode', 'blob')):
        raise source.ContractError(f'DroidSpaces consumed mode/blob changed: {path}')
    return dict(expected=pin, observed=live, source_commit=pin,
                projection=old['projection'])


def verify_remote(live, workspace):
    pin, _ = pinned_contract(workspace)
    try:
        if not isinstance(live, str) or git.HEX40.fullmatch(live) is None:
            raise source.ContractError('DroidSpaces observed live SHA is malformed')
        root = pathlib.Path(os.environ['TMPDIR'])
        storage.safe(root)
        storage.disk(root)

        def check_ref():
            raw = git._run(['git', 'ls-remote', '--refs', URL, REF], timeout=60).stdout
            if raw != f'{live}\t{REF}\n'.encode():
                raise source.ContractError('DroidSpaces live ref changed or is malformed during proof')

        check_ref()
        with tempfile.TemporaryDirectory(prefix='droidspaces-freshness-', dir=root) as directory:
            repository = pathlib.Path(directory) / 'audit.git'
            git._run(['git', 'init', '--bare', str(repository)])
            git._run(['git', f'--git-dir={repository}', 'fetch', '--no-tags',
                      f'--depth={git.MAX_FORWARD_COMMITS + 1}', URL, live], timeout=120)
            if pin != live:
                git._run(['git', f'--git-dir={repository}', 'fetch', '--no-tags',
                          '--depth=1', URL, pin], timeout=120)
            evidence = assert_current(repository, live, workspace)
        check_ref()
        return evidence
    except (source.ContractError, gki.ContractError, git.SemanticFreshnessError) as error:
        raise source.ContractError(f'DroidSpaces expected={pin} observed={live}: {error}') from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=pathlib.Path, required=True)
    parser.add_argument('--live', required=True)
    args = parser.parse_args()
    try:
        evidence = verify_remote(args.live, args.workspace.resolve())
    except (OSError, ValueError, KeyError, TypeError, source.ContractError,
            gki.ContractError, git.SemanticFreshnessError) as error:
        parser.error(str(error))
    print(f"DroidSpaces consumed inputs current: expected={evidence['expected']} observed={evidence['observed']}")


if __name__ == '__main__':
    main()
