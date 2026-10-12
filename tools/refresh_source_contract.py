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
    if (plan.get('schema_version') != 2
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


def finish(manifest, root):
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
            head = subprocess.check_output(['git', '-C', directory, 'rev-parse', 'HEAD'], text=True).strip()
            delta = subprocess.check_output(['git', '-C', directory, 'diff', '--binary', 'HEAD'])
            repositories[str(path.relative_to(root))] = dict(commit=head, diff_sha256=hashlib.sha256(delta).hexdigest())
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
    freshness = root / 'kernelsu-official-freshness.json'
    if freshness.exists():
        result['official_kernel_freshness'] = json.loads(freshness.read_text())
    if any(project['path'] == 'build' for project in inputs['projects']):
        try:
            from .kernelsu_kbuild_context import verify
        except ImportError:
            from kernelsu_kbuild_context import verify
        identity = result['official_kernel_freshness']['pre_build']['identity']
        result['kernelsu_kbuild_context'] = verify(
            root, repositories['kernel/KernelSU-Next']['commit'], str(identity['version']), identity['tag'])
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
            repositories['kernel/KernelSU-Next']['commit'])
    (root / 'source-integration.json').write_text(json.dumps(result, indent=2, sort_keys=True) + '\n')
    print('SOURCE_INTEGRATION_READY=' + str(root / 'source-integration.json'))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Production source preparation boundary; never compiles or publishes.')
    parser.add_argument('command', choices=('prepare', 'finish'))
    parser.add_argument('manifest', type=pathlib.Path)
    parser.add_argument('root', type=pathlib.Path)
    args = parser.parse_args()
    try:
        (prepare if args.command == 'prepare' else finish)(args.manifest, args.root)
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
        for key,path,constant in [('KERNELSU_COMMIT','kernel/setup.sh','KERNELSU_SETUP_SHA256'),
                                  ('BASEBAND_GUARD_COMMIT','setup.sh','BASEBAND_GUARD_SETUP_SHA256')]:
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
