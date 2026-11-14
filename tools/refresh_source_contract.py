"""Check existing build-time source contracts during component discovery."""
import hashlib
import importlib.util
import json
import pathlib
import re
import os
import subprocess
import tempfile
import xml.etree.ElementTree as ET
try:
    from . import kernel_patches_semantic_freshness as git
    from . import gki_6_6_contract as gki
except ImportError:
    import kernel_patches_semantic_freshness as git
    import gki_6_6_contract as gki

class ContractError(RuntimeError):
    pass

def blob(repository,commit,path):
    mode,oid=git._blob_identity(repository,commit,path)
    raw=git._run(['git',f'--git-dir={repository}','show',f'{commit}:{path}']).stdout
    return raw,dict(commit=commit,path=path,mode=mode,blob=oid,sha256=hashlib.sha256(raw).hexdigest())

def fixed_blob(repository,commit,path,expected):
    _,evidence=blob(repository,commit,path)
    if evidence['sha256'] != expected:
        raise ContractError(f'fixed build input changed: {path}; review the incompatible source contract')
    return evidence


BAKASU_URL = 'https://github.com/Baka-SU/BakaSU.git'
BAKASU_REF = 'refs/heads/main'


def discover_bakasu(old, family, audit_root, ls_remote, fetch, git_text, fetch_tags):
    """Observe main twice around a source and complete-history audit."""
    new = ls_remote(BAKASU_URL, BAKASU_REF)
    repository = audit_root / 'bakasu-candidate.git'
    fetch(repository, BAKASU_URL, BAKASU_REF, old, new)
    fetch_tags(repository)
    result = bakasu_snapshot(repository, old, new, family, git_text, audit_root)
    if ls_remote(BAKASU_URL, BAKASU_REF) != new:
        raise ContractError('BakaSU main moved during source audit')
    return result


def bakasu_snapshot(repository, old, new, family, git_text, scratch):
    """Derive a candidate from complete Git history and the selected Git blobs.

    The caller owns transport, including fetching tags and checking main again
    after this audit. This proof is neither calibration nor release approval.
    """
    try:
        from . import bakasu_source, bakasu_contract
    except ImportError:
        import bakasu_source, bakasu_contract
    if family not in ('android12-5.10', 'android15-6.6'):
        raise ContractError('unknown BakaSU source family')
    if any(not isinstance(pin, str) or re.fullmatch('[0-9a-f]{40}', pin) is None
           or pin == '0' * 40 for pin in (old, new)):
        raise ContractError('invalid BakaSU source revision')
    if git_text(repository, 'rev-parse', '--is-shallow-repository') != 'false':
        raise ContractError('BakaSU version requires complete Git history')
    if (git_text(repository, 'rev-parse', 'refs/audit/live^{commit}') != new
            or git_text(repository, 'rev-parse', old + '^{commit}') != old):
        raise ContractError('BakaSU audited revision changed')
    if git_text(repository, 'merge-base', old, new) != old:
        raise ContractError('BakaSU main is not forward or unchanged')
    count = git_text(repository, 'rev-list', '--count', new)
    if re.fullmatch('[1-9][0-9]*', count) is None:
        raise ContractError('invalid BakaSU commit count')
    tag = git_text(repository, 'describe', '--tags', '--abbrev=0', new)
    # Validate the tag before using it as a Git revision.
    if re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.]+)?', tag) is None:
        raise ContractError('invalid BakaSU version tag')
    tag_commit = git_text(repository, 'rev-parse', 'refs/tags/' + tag + '^{commit}')
    selected = bakasu_source.validate_identity(dict(
        commit=new, commit_count=int(count), tag=tag, tag_commit=tag_commit))
    if git_text(repository, 'merge-base', tag_commit, new) != tag_commit:
        raise ContractError('BakaSU version tag is not an ancestor')
    with tempfile.TemporaryDirectory(prefix='bakasu-source-', dir=scratch) as directory:
        checkout = pathlib.Path(directory)
        hashes = {}
        modes = {}
        paths = bakasu_source.SOURCE_PATHS
        if family in ('android12-5.10', 'android15-6.6'):
            try:
                from . import android12_bakasu_source as a12
            except ImportError:
                import android12_bakasu_source as a12
            kbuild, _ = blob(repository, new, 'kernel/Kbuild')
            if hashlib.sha256(kbuild).hexdigest() == a12.HASHES['kernel/Kbuild']:
                paths = tuple(a12.HASHES)
        for name in paths:
            if name == 'kernel/include/uapi':
                # Capture link text, never dereference a Git symlink.
                tree = git_text(repository, 'ls-tree', new, '--', name).split()
                raw = git_text(repository, 'show', f'{new}:{name}').encode()
                if (len(tree) != 4 or tree[:2] != ['120000', 'blob'] or tree[3] != name
                        or tree[2] != hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()):
                    raise ContractError('BakaSU UAPI Git link changed')
                evidence = dict(commit=new, path=name, mode='120000', sha256=hashlib.sha256(raw).hexdigest())
            else:
                raw, evidence = blob(repository, new, name)
            if (evidence.get('commit') != new or evidence.get('path') != name
                    or evidence.get('mode') not in (('120000',) if name == 'kernel/include/uapi' else ('100644', '100755'))
                    or evidence.get('sha256') != hashlib.sha256(raw).hexdigest()):
                raise ContractError('BakaSU Git blob binding changed: ' + name)
            if len(paths) > len(bakasu_source.SOURCE_PATHS) and evidence['mode'] != a12.MODES[name]:
                raise ContractError('BakaSU Git mode changed: ' + name)
            destination = checkout / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if name == 'kernel/include/uapi':
                destination.symlink_to(raw.decode())
            else:
                destination.write_bytes(raw)
            hashes[name] = evidence['sha256']
            modes[name] = evidence['mode']
        source = bakasu_source.candidate(checkout, selected, hashes,
                    modes=modes if len(paths) > len(bakasu_source.SOURCE_PATHS) else None)
        transformation = bakasu_source.apply(checkout, source=source)
        if bakasu_source.verify(checkout, source=source) != transformation:
            raise ContractError('BakaSU transformed source proof changed')
    return dict(family=family, component=dict(
        name='BakaSU', url=BAKASU_URL, ref=BAKASU_REF, old=old, new=new,
        relation='unchanged' if old == new else 'forward'),
        identity=bakasu_contract.identity(source=source), source=source,
        transformation=transformation)


DROIDSPACES_FIELD = 'droidspaces_source_contract'
HISTORICAL_PLAN_SHA256 = 'deafd290e1b882990ebeb8b0edaf54c8dfa48e819f6a934df7c95a9539f9348a'


def droidspaces_snapshot(repository, commit):
    raw, document = blob(repository, commit, gki.EXPECTED_DOCUMENT['path'])
    try:
        projection = gki.document_projection(raw)
    except gki.ContractError as error:
        raise ContractError(f"{gki.EXPECTED_DOCUMENT['path']}: {error}") from error
    patch = fixed_blob(repository, commit, gki.EXPECTED_PATCH['path'], gki.EXPECTED_PATCH['sha256'])
    tree = git._run(['git', f'--git-dir={repository}', 'rev-parse', f'{commit}^{{tree}}']).stdout.decode().strip()
    return dict(commit=commit, tree=tree, document=document, kmi_patch=patch, projection=projection)


def droidspaces_evidence(repository, component):
    return dict(schema_version=1, **{side: droidspaces_snapshot(repository, component[side])
                                  for side in ('old', 'new')})


def validate_droidspaces_evidence(plan, contract, *, applied=False, require=False):
    """Offline structure/binding only. New apply separately re-proves Git objects."""
    evidence = plan.get(DROIDSPACES_FIELD)
    if evidence is None:
        historical = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if (not require and applied and historical == HISTORICAL_PLAN_SHA256
                and contract['document'] == gki.EXPECTED_DOCUMENT
                and contract['config_groups'] == gki.EXPECTED_GROUPS
                and contract['source_commit'] == plan['components']['droidspaces']['new']):
            return
        raise ContractError('DroidSpaces source evidence is required')
    baka_plan = (type(plan.get('schema_version')) is int and plan['schema_version'] == 3
                 and plan.get('family') == 'android15-6.6'
                 and plan.get('root_implementation') == 'bakasu'
                 and set(plan.get('components', {})) == {'bakasu', 'susfs', 'kernel_patches',
                     'anykernel3', 'baseband_guard', 'droidspaces'})
    legacy_plan = (type(plan.get('schema_version')) is int and plan['schema_version'] == 2
                   and 'root_implementation' not in plan and 'family' not in plan)
    if (not (baka_plan or legacy_plan)
            or not isinstance(evidence, dict) or set(evidence) != {'schema_version', 'old', 'new'}
            or type(evidence['schema_version']) is not int or evidence['schema_version'] != 1):
        raise ContractError('DroidSpaces source evidence schema changed')
    component = plan['components']['droidspaces']
    for side in ('old', 'new'):
        item = evidence[side]
        if (not isinstance(item, dict) or set(item) != {'commit', 'tree', 'document', 'kmi_patch', 'projection'}
                or item['commit'] != component[side] or item['tree'] != component[side+'_tree']
                or item['projection'] not in (gki.reviewed_document_projection(),
                    gki.reviewed_document_projection(gki.NAT6_GROUPS),
                    gki.reviewed_document_projection(gki.MACVLAN_GROUPS))):
            raise ContractError('DroidSpaces source commit/tree/projection binding changed')
        for key, expected in [('document', gki.EXPECTED_DOCUMENT), ('kmi_patch', gki.EXPECTED_PATCH)]:
            record = item[key]
            if (not isinstance(record, dict) or set(record) != {'commit', 'path', 'mode', 'blob', 'sha256'}
                    or record['commit'] != item['commit'] or record['path'] != expected['path']
                    or record['mode'] not in {'100644', '100755'}
                    or re.fullmatch('[0-9a-f]{40}', str(record['blob'])) is None
                    or re.fullmatch('[0-9a-f]{64}', str(record['sha256'])) is None
                    or (key == 'kmi_patch' and record['sha256'] != expected['sha256'])):
                raise ContractError('DroidSpaces source blob identity changed')
    if component['old'] == component['new'] and evidence['old'] != evidence['new']:
        raise ContractError('DroidSpaces unchanged source evidence differs')
    selected = evidence['new' if applied else 'old']
    if (contract['source_commit'] != selected['commit']
            or contract['document'] != {key: selected['document'][key] for key in ('path', 'sha256')}
            or contract['kmi_patch'] != gki.EXPECTED_PATCH
            or contract['config_groups'] != selected['projection']['config_groups']):
        raise ContractError('DroidSpaces profile/source evidence binding changed')


def reprove_droidspaces(plan):
    """Bounded exact-source fetch into private disk scratch; no checkout or setup."""
    try:
        from . import disk_storage as storage
    except ImportError:
        import disk_storage as storage
    root = pathlib.Path(os.environ['TMPDIR'])
    if not root.is_absolute() or not root.is_dir():
        raise ContractError('DroidSpaces source proof requires an absolute disk TMPDIR')
    storage.safe(root)
    storage.disk(root)
    component = plan['components']['droidspaces']
    def live():
        lines = git._run(['git', 'ls-remote', '--refs', component['url'], component['ref']], timeout=60).stdout.decode().splitlines()
        if len(lines) != 1 or lines[0].split() != [component['new'], component['ref']]:
            raise ContractError('DroidSpaces live ref moved during source proof')
    live()
    with tempfile.TemporaryDirectory(prefix='droidspaces-proof-', dir=root) as directory:
        repository = pathlib.Path(directory) / 'source.git'
        git._run(['git', 'init', '--bare', str(repository)])
        for commit in sorted({component['old'], component['new']}):
            git._run(['git', f'--git-dir={repository}', 'fetch', '--depth=1', '--no-tags', component['url'], commit], timeout=120)
        if droidspaces_evidence(repository, component) != plan.get(DROIDSPACES_FIELD):
            raise ContractError('DroidSpaces exact source proof differs from reviewed plan')
    live()


def source_projects(manifest):
    """Only source projects consumed by preparation; no compiler/prebuilt sync."""
    tree = ET.parse(manifest).getroot()
    remotes = {item.attrib['name']: item.attrib['fetch'] for item in tree.findall('remote')}
    default = tree.find('default')
    projects = []
    for item in tree.findall('project'):
        path = item.attrib.get('path', item.attrib['name'])
        if path not in ('common', 'build', 'build/kernel'):
            continue
        commit = item.attrib.get('revision', '')
        remote = item.attrib.get('remote', default.attrib.get('remote') if default is not None else None)
        fetch = remotes.get(remote, '')
        # repo resolves this against https://android.googlesource.com/kernel/manifest.
        if fetch == '..':
            fetch = 'https://android.googlesource.com'
        url = fetch.rstrip('/') + '/' + item.attrib['name']
        if not re.fullmatch('[0-9a-f]{40}', commit) or not url.startswith('https://android.googlesource.com/'):
            raise ContractError('source preparation requires exact HTTPS manifest source projects')
        projects.append(dict(path=path, commit=commit, url=url))
    if sorted(p['path'] for p in projects) not in (['build', 'common'], ['build/kernel', 'common']):
        raise ContractError('source preparation manifest projects are missing or ambiguous')
    return projects


def checked(command, **kwargs):
    print('+ ' + ' '.join(map(str, command)), flush=True)
    return subprocess.run(command, check=True, **kwargs)


def prepare(manifest, root):
    try:
        from . import disk_storage as storage
    except ImportError:
        import disk_storage as storage
    storage.safe(root)
    if not root.is_absolute() or root.exists() or root.is_symlink():
        raise ContractError('source preparation requires a new absolute disk directory')
    storage.disk(root.parent)
    projects = source_projects(manifest)
    root.mkdir(mode=0o700)
    (root / 'tmp').mkdir(mode=0o700)
    (root / 'pycache').mkdir(mode=0o700)
    os.environ['TMPDIR'] = str(root / 'tmp')
    os.environ['PYTHONPYCACHEPREFIX'] = str(root / 'pycache')
    for project in projects:
        directory = root / 'kernel' / project['path']
        checked(['git', 'init', '-q', str(directory)])
        checked(['git', '-C', str(directory), 'fetch', '--depth=1', '--no-tags',
                 project['url'], project['commit']], timeout=600)
        checked(['git', '-C', str(directory), 'checkout', '-q', '--detach', project['commit']])
        project['tree'] = subprocess.check_output(
            ['git', '-C', str(directory), 'rev-parse', 'HEAD^{tree}'], text=True).strip()
    (root / 'source-inputs.json').write_text(json.dumps(dict(
        manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(), projects=projects),
        indent=2, sort_keys=True) + '\n')


def repository_state(path):
    """Commit, tracked delta and untracked files of one integrated repository.

    diff_sha256 keeps its recorded meaning (git diff --binary HEAD, tracked
    files only); untracked_sha256 covers files added by integration, such as
    copied SUSFS sources, as sorted paths with their content digests.
    """
    directory = str(path)
    head = subprocess.check_output(['git', '-C', directory, 'rev-parse', 'HEAD'], text=True).strip()
    delta = subprocess.check_output(['git', '-C', directory, 'diff', '--binary', 'HEAD'])
    listing = subprocess.check_output(['git', '-C', directory, 'ls-files', '--others', '--exclude-standard', '-z'])
    untracked = hashlib.sha256()
    for name in sorted(item for item in listing.split(b'\0') if item and not item.endswith(b'/')):
        entry = path / os.fsdecode(name)
        content = (b'symlink:' + os.fsencode(os.readlink(entry))) if entry.is_symlink() else entry.read_bytes()
        untracked.update(name + b'\0' + hashlib.sha256(content).hexdigest().encode() + b'\n')
    return dict(commit=head, diff_sha256=hashlib.sha256(delta).hexdigest(), untracked_sha256=untracked.hexdigest())


def finish(manifest, root, *, workspace=None, family=None):
    inputs = json.loads((root / 'source-inputs.json').read_text())
    if inputs['manifest_sha256'] != hashlib.sha256(manifest.read_bytes()).hexdigest():
        raise ContractError('source preparation manifest changed')
    for project in inputs['projects']:
        directory = root / 'kernel' / project['path']
        if subprocess.check_output(['git', '-C', str(directory), 'rev-parse', 'HEAD'], text=True).strip() != project['commit']:
            raise ContractError('source preparation changed source commit')
    repositories = {}
    for directory, names, files in os.walk(root):
        if '.git' in names:
            names.remove('.git')
            path = pathlib.Path(directory)
            repositories[str(path.relative_to(root))] = repository_state(path)
        for name in files:
            if not name.endswith('.rej'):
                continue
            path = pathlib.Path(directory) / name
            raise ContractError(f'source preparation left a patch reject: {path.relative_to(root)}')
    result = dict(kind='source-integration-only', compilation_performed=False,
                  inputs=inputs, repositories=repositories)
    if any(project['path'] == 'build/kernel' for project in inputs['projects']):
        try:
            from .susfs_source_context import load_evidence
        except ImportError:
            from susfs_source_context import load_evidence
        common = next(project for project in inputs['projects'] if project['path'] == 'common')
        result['susfs_source_context'] = load_evidence(root, repositories['susfs4ksu']['commit'], common['commit'])
    try:
        from . import bakasu_contract, bakasu_source
    except ImportError:
        import bakasu_contract, bakasu_source
    workspace = pathlib.Path(__file__).resolve().parents[1] if workspace is None else workspace
    family = ('android12' if any(p['path'] == 'build' for p in inputs['projects']) else 'android15') if family is None else family
    selection = bakasu_contract.active_selection(workspace, family)
    selected = bakasu_contract.selected_identity(selection)
    source = None if selection is None else selection['source']
    if repositories.get('kernel/BakaSU', {}).get('commit') != selected['commit']:
        raise ContractError('source integration BakaSU commit changed')
    result['bakasu_source'] = bakasu_contract.load_source_evidence(root, source=source, family=family)
    bakasu_source.verify(root / 'kernel/BakaSU', source=source, family=family)
    result['root_pin_integrity'] = json.loads((root / 'bakasu-pin-integrity.json').read_text())
    expected = dict(schema_version=1, policy='frozen-immutable-pins',
                    identity=selected, phases=['pre_build'])
    if result['root_pin_integrity'] != expected:
        raise ContractError('source integration BakaSU pin evidence changed')
    if any(project['path'] == 'build' for project in inputs['projects']):
        try:
            from .susfs_statfs_context import verify as verify_statfs
        except ImportError:
            from susfs_statfs_context import verify as verify_statfs
        result['susfs_statfs_context'] = verify_statfs(
            root, repositories['susfs4ksu']['commit'], repositories['kernel/common']['commit'])
        try:
            from .susfs_read_context import verify as verify_read
        except ImportError:
            from susfs_read_context import verify as verify_read
        result['susfs_read_context'] = verify_read(
            root, repositories['susfs4ksu']['commit'], repositories['kernel/common']['commit'],
            repositories['kernel/BakaSU']['commit'], source=source)
    elif family == 'android15':
        try:
            from .susfs_read_context import verify as verify_read
        except ImportError:
            from susfs_read_context import verify as verify_read
        result['susfs_read_context'] = verify_read(
            root, repositories['susfs4ksu']['commit'], repositories['kernel/common']['commit'],
            repositories['kernel/BakaSU']['commit'], source=source, family=family)
    (root / 'source-integration.json').write_text(json.dumps(result, indent=2, sort_keys=True) + '\n')
    print('SOURCE_INTEGRATION_READY=' + str(root / 'source-integration.json'))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Production source preparation boundary; never compiles or publishes.')
    parser.add_argument('command', choices=('prepare', 'finish'))
    parser.add_argument('manifest', type=pathlib.Path)
    parser.add_argument('root', type=pathlib.Path)
    parser.add_argument('--workspace', type=pathlib.Path)
    parser.add_argument('--family', choices=('android12', 'android15'))
    args = parser.parse_args()
    try:
        if args.command == 'prepare':
            prepare(args.manifest, args.root)
        else:
            finish(args.manifest, args.root, workspace=args.workspace, family=args.family)
    except (ContractError, OSError, subprocess.SubprocessError) as error:
        parser.error(str(error))

def audit(workspace,repositories,components,family,audit_root):
    """No setup scripts execute. Narrow source files feed existing validators."""
    evidence={}
    def pin(key):return components[key]['new']
    if family=='android12-5.10':
        build=(workspace/'build-gki-5.10.sh').read_text()
        def assignment(name):
            matches=re.findall(r'^readonly '+re.escape(name)+r'="([^"\n]+)"$',build,re.M)
            if len(matches)!=1:raise ContractError(f'ambiguous fixed build input: {name}')
            return matches[0]
        for key,path,constant in [('BASEBAND_GUARD_COMMIT','setup.sh','BASEBAND_GUARD_SETUP_SHA256')]:
            evidence[key]=fixed_blob(repositories[key],pin(key),path,assignment(constant))
        bbg='BASEBAND_GUARD_COMMIT'
    elif family=='android15-6.6':
        data=json.loads((workspace/'.github/config/android15-6.6.json').read_text())
        evidence[DROIDSPACES_FIELD] = droidspaces_evidence(repositories['droidspaces'], components['droidspaces'])
        for key,items in [('kernel_patches',data['build_profile']['performance_patches'])]:
            evidence[key]=[fixed_blob(repositories[key],pin(key),item['path'],item['sha256']) for item in items]
        bbg='baseband_guard'
    else:raise ContractError('unknown source audit family')
    spec=importlib.util.spec_from_file_location('refresh_bbg_contract',workspace/'tools/baseband-guard-contract.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    directory=audit_root/'baseband-source'
    directory.mkdir(mode=0o700)
    for name in module.AUDITED_FILES:
        raw,_=blob(repositories[bbg],pin(bbg),name)
        (directory/name).write_bytes(raw)
    try:
        evidence['baseband_source_contract']=module.verify_source(directory,pin(bbg),verify_git=False)
    except module.ContractError as error:
        raise ContractError(str(error)) from error
    return evidence
