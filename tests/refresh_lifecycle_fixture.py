"""Owned-file lifecycle fixtures. No kernel build or real calibration evidence."""
import copy
import hashlib
import json
import os
import pathlib
import stat
import subprocess
import sys
from unittest import mock
from tests.nomount_fixture import nomount_observation
try:
    from tests import official_freshness_fixture as freshness_fixture
except ImportError:
    import official_freshness_fixture as freshness_fixture
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
from tools import refresh_android12_components as a12
from tools import refresh_android15_6_6_components as a15
from tools import kernel_patches_semantic_freshness as provider
OWNED = ('build-gki-5.10.sh', 'tests/validate-host-build.sh', 'tests/test_gki_6_6_pipeline.py',
         'tests/test_wild_upstream_contract.py', '.github/config/android15-6.6.json',
         '.github/config/nomount.json', 'reproducibility/latest-component-refresh.json',
         'reproducibility/latest-component-refresh-approval.json',
         'reproducibility/android15-6.6-component-refresh.json',
         'reproducibility/android15-6.6-component-refresh-approval.json')
def digest(raw): return hashlib.sha256(raw).hexdigest()
def profile(): return json.loads((ROOT/'.github/config/android15-6.6.json').read_text())
def paths(family):
    return ('tools/refresh_android12_components.py', 'reproducibility/latest-component-refresh.json') if family == 'a12' else ('tools/refresh_android15_6_6_components.py', 'reproducibility/android15-6.6-component-refresh.json')

def nomount_transition(pair):
    transition = dict(old=pair, new=pair, audit=None)
    if pair['commit'] == a12.nomount_refresh.APPROVED_COMMIT:
        transition['freshness'] = copy.deepcopy(a12.nomount_refresh.SNAPSHOT_FRESHNESS)
    return transition

def droidspaces_evidence(component, contract, advance_document=False, document=None):
    """Synthetic tree/commit bindings, authentic document bytes or labeled legacy edits.

    Never use this fixture as live source proof. Production reproof is substituted
    only in explicitly synthetic lifecycle tests.
    """
    source = a15.refresh_source_contract
    fixture = json.loads((ROOT/'tests/fixtures/droidspaces-kernel-configuration.json').read_text())
    documents = [*fixture['documents'], fixture['current_document_ff39a376'],
                 fixture['nat6_document_92cee270'], fixture['current_document_746a9e1e']]
    selected = None
    if document is not None:
        assert document == 'macvlan_document_4389e456'
        selected, = [item for item in documents
                     if item['commit'] == '4389e4566c6dc7c4a3ff11954bbc302b361fd2ee']
        assert selected['sha256'] == '3772e585d13615165c9ab575bb1ce5e2718cc8c591802b6a93831004d2ed2329'
        assert component['new'] == selected['commit']
    def synthetic(raw, commit):
        headings = (b'### Legacy Kernel Considerations (4.19 and below)\n',
                    b'### Legacy kernel considerations (4.19 and below)\n',
                    b'## Non-GKI kernels (3.18 to 4.19)\n')
        heading, = [heading for heading in headings if raw.count(heading) == 1]
        result = raw.replace(heading, heading + ('\nSynthetic legacy-only note '+commit+'\n').encode(), 1)
        assert result != raw and digest(result) != digest(raw)
        assert source.gki.document_projection(result) == source.gki.document_projection(raw)
        return result
    raw_documents = [item['text'].encode() for item in documents]
    for item, raw in zip(documents, raw_documents):
        assert digest(raw) == item['sha256']
    candidates = [(base, raw) for base in raw_documents
                  for raw in (base, synthetic(base, contract['source_commit']))]
    match = next(((base, raw) for base, raw in candidates
                  if digest(raw) == contract['document']['sha256']), None)
    assert match is not None, 'unknown DroidSpaces fixture document digest'
    base, original = match
    def record(commit, path, raw):
        return dict(commit=commit, path=path, mode='100644', sha256=digest(raw),
                    blob=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest())
    snapshots = {}
    for side in ('old', 'new'):
        commit = component[side]
        raw = original
        changing = side == 'new' and advance_document and component['old'] != commit
        if changing:
            raw = selected['text'].encode() if selected else synthetic(base, commit)
            assert raw != original and digest(raw) != digest(original)
        item = record(commit, source.gki.EXPECTED_DOCUMENT['path'], raw)
        if not (side == 'new' and advance_document and component['old'] != commit):
            assert item['sha256'] == contract['document']['sha256']
        snapshots[side] = dict(commit=commit, tree=component[side+'_tree'], document=item,
            kmi_patch=record(commit, fixture['patch']['path'], fixture['patch']['text'].encode()),
            projection=source.gki.document_projection(raw))
    return dict(schema_version=1, **snapshots)

def source_audit(workspace, repositories, components, family, audit_root):
    assert family == 'android15-6.6'
    data = json.loads((workspace/'.github/config/android15-6.6.json').read_text())
    return {a15.refresh_source_contract.DROIDSPACES_FIELD:
            droidspaces_evidence(components['droidspaces'], data['droidspaces_contract'])}
def plan(family, advance=False, bridge=False, document=None):
    """Construct from a state, never from the old/new tuple in its previous plan."""
    module = a12 if family == 'a12' else a15
    previous = json.loads((ROOT/paths(family)[1]).read_text())
    build = (ROOT/'build-gki-5.10.sh').read_text(); data = profile()
    pair = module.nomount_identity()
    source = a12.selected_source_identity(build) if family == 'a12' else a15.selected_source_identity(data)
    manifest = a12.resolved_manifest_identity(build) if family == 'a12' else data['resolved_manifest']
    parts = {}
    for key, meta in module.COMPONENTS.items():
        old = a12.one_assignment(build,key) if family == 'a12' else data['dependencies'][key]
        moving = advance and 'KERNELSU' not in key and 'kernelsu' not in key
        new = hashlib.sha1(('synthetic-forward:'+old).encode()).hexdigest() if moving else old
        if document is not None and key == 'droidspaces':
            assert family == 'a15' and advance
            assert document == 'macvlan_document_4389e456'
            new = '4389e4566c6dc7c4a3ff11954bbc302b361fd2ee'
        moving = new != old
        tree = previous['components'][key]['new_tree']
        parts[key] = dict(meta,old=old,new=new,relation='forward' if moving else 'unchanged',
                         old_tree=tree,new_tree=new if moving else tree,new_subject='synthetic lifecycle fixture',
                         changed_paths=['M\tfixture/consumed.c'] if moving else [],forward_commit_count=int(moving))
        if family == 'a15':
            parts[key]['reverse_commit_count'] = 0
            if key == 'kernelsu_next':
                parts[key].update(old_integrated_kernel_tree=tree,new_integrated_kernel_tree=tree,integrated_kernel_changed_paths=[])
    if bridge:
        assert advance
        key, target = ('KERNEL_PATCHES_COMMIT', 'android12-5.10') if family == 'a12' else ('kernel_patches', 'android15-6.6')
        item = parts[key]
        item.update(relation=provider.BRIDGE_RELATION, forward_commit_count=None,
                    semantic_bridge=dict(anchor=hashlib.sha1(('synthetic-reviewed-anchor:'+item['old']).encode()).hexdigest(),
                        parent=provider.SEMANTIC_PARENT, changed_paths=[provider.SEMANTIC_CHANGED_PATH],
                        consumed_blobs={path:['100644', hashlib.sha1(('fixture-blob:'+path).encode()).hexdigest()]
                                        for path in provider.consumed_paths(ROOT)[target]},
                        forward_commits=[item['new']], forward_commit_count=1))
        if family == 'a15': item['reverse_commit_count'] = None
    if family == 'a12':
        ksu = {f'{kind}_{key.lower()}':a12.one_assignment(build,'KERNELSU_'+key)
               for key in ('TAG','TAG_OBJECT','TAG_COMMIT') for kind in ('current','version')}
        ksu.update(merge_base=a12.one_assignment(build,'KERNELSU_BASE_COMMIT'),
                   expected_version=int(a12.one_assignment(build,'EXPECTED_KERNELSU_VERSION')))
        recovery = a12.calibration_is_pending(build) or a12.calibration_is_stale(build)
        policy = dict(selected_source='pinned-live-lts-head-fail-if-branch-advances',
                      component_updates='review-moving-refs-without-changing-source',
                      calibration='selected-source-dependent-fail-closed',rewrites='fail-closed-for-human-review',
                      toolchain=a12.CURRENT_TOOLCHAIN_POLICY)
    else:
        ident = data['kernelsu_identity']
        ksu = {f'{kind}_{key}':ident[key] for key in ('tag','tag_object','tag_commit') for kind in ('current','version')}
        ksu.update(merge_base=data['dependencies']['kernelsu_base'],expected_version=ident['version'],current_version=ident['version'])
        ksu.update({k:v for k,v in parts['kernelsu_next'].items() if k not in {'name','url','ref','old','new','relation'}})
        recovery = a15.calibration_state(data) in {'pending','stale'}
        policy = dict(selected_source='pinned-live-lts-head-fail-if-branch-advances',
                      toolchain='immutable-official-clang-r510928-fulllto',rewrites='fail-closed')
    result = dict(schema_version=2,base_repository_commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
                  components=parts,kernelsu=ksu,policy=policy,selected_source=source,resolved_manifest=manifest,
                  susfs_patches=module.SUSFS_PATCH_IDENTITY,calibration_required=bool(advance or recovery),
                  changes_detected=bool(advance or recovery))
    transition = nomount_transition(pair)
    if family == 'a12': result.update(nomount=pair,nomount_transition=transition, host_contract=a12.current_host_contract(build))
    else:
        result.update(nomount=transition,official_toolchain=data['official_toolchain'])
        result[a15.refresh_source_contract.DROIDSPACES_FIELD] = droidspaces_evidence(
            parts['droidspaces'], data['droidspaces_contract'], advance_document=advance,
            document=document)
        if recovery: result['recalibration_requested'] = True
    result[module.official_freshness.FIELD] = freshness_fixture.reprove(result)
    if family == 'a15' and 'reviewed_integration' in previous.get(module.official_freshness.FIELD, {}):
        # These cycles leave KernelSU unchanged. Its persisted selection and
        # consumed proof belong to that pair, including across synthetic freeze.
        prior = module.official_freshness.prior_observation(ROOT/paths(family)[1])
        module.official_freshness.validate_recorded(prior, *module.official_freshness.plan_tuple(result))
        result[module.official_freshness.FIELD] = copy.deepcopy(prior)
    module.validate_plan(result,build if family=='a12' else data)
    return result

def calibration(family, plan_path, result_path, candidate='a'*40):
    module = a12 if family == 'a12' else a15
    reviewed=json.loads(plan_path.read_text());ksu=reviewed['kernelsu']
    build=(ROOT/'build-gki-5.10.sh').read_text();data=profile()
    result=dict(schema_version=1,kind='android12-gki-calibration' if family=='a12' else 'android15-6.6-calibration',
                candidate_repository_commit=candidate,base_repository_commit=reviewed['base_repository_commit'],
                refresh_plan_sha256=digest(plan_path.read_bytes()),forgejo_run_id=999,forgejo_run_attempt=1,
                freshness={k:'passed' for k in ('pre_build','post_compile','pre_package')},
                terminal_reason='calibration-sentinel',publishable=False,nomount=module.nomount_identity(),
                susfs_patches=module.SUSFS_PATCH_IDENTITY,selected_source=reviewed['selected_source'],
                resolved_manifest=reviewed['resolved_manifest'],
                kernelsu=dict(version=ksu['expected_version'],tag=ksu['version_tag'],tag_object=ksu['version_tag_object'],tag_commit=ksu['version_tag_commit']),
                hashes=dict(normal_image_sha256='1a'*32,normalized_config_sha256='3c'*32))
    if family=='a12':
        result.update(host_contract=a12.current_host_contract(build), kernel_release=a12.one_assignment(build,'EXPECTED_KERNEL_RELEASE'),
                      toolchain=dict(name=a12.one_assignment(build,'TOOLCHAIN_NAME'),version=a12.one_assignment(build,'TOOLCHAIN_CLANG_VERSION')))
    else:
        # Synthetic observations only: no kernel was built by this fixture.
        gki = a15.refresh_source_contract.gki
        result.update(nomount_requested_value=data['build_profile']['nomount_requested_value'],
                      observed_build_identity=gki.observed_build_identity(
                          data, data['build_identity']['kernel_release'],
                          gki.wild_build_epoch(data), candidate),
                      candidate_config_sha256=digest((ROOT/'.github/config/android15-6.6.json').read_bytes()),
                      components=data['dependencies'],droidspaces_contract=data['droidspaces_contract'],
                      build_identity=data['build_identity'],toolchain=data['official_toolchain'])
    result.update(freshness_fixture.calibration_phases(reviewed))
    result_path.write_text(json.dumps(result,indent=2,sort_keys=True)+'\n')
    return candidate

def freeze_cli(family, plan_path, result_path, *, nomount_head=None):
    """Execute production CLI; only supply the absent synthetic candidate Git identity.

    A real workflow creates a candidate commit. This test must never create one.
    Current live freshness is substituted for synthetic dependency identities.
    All other Git queries and every recorded apply/freeze validator run unchanged.
    """
    module=a12 if family=='a12' else a15
    candidate=json.loads(result_path.read_text())['candidate_repository_commit']
    original=module.run
    def run(command, **kwargs):
        if command[:1]==['git'] and command[-2:]==['rev-parse','HEAD']:
            return subprocess.CompletedProcess(command,0,(candidate+'\n').encode(),b'')
        return original(command,**kwargs)
    argv=[str(ROOT/paths(family)[0]),'freeze','--plan',str(plan_path),'--result',str(result_path),
          '--expected-plan-sha256',digest(plan_path.read_bytes()),'--approving-actor','fixture']
    if family=='a12':argv+=['--source',f'forgejo-refresh-run-999-commit-{candidate}']
    with nomount_observation(module, nomount_head), mock.patch.object(module.official_freshness, 'verify_remote', side_effect=freshness_fixture.remote), mock.patch.object(module,'run',side_effect=run),mock.patch.object(sys,'argv',argv),mock.patch.dict(os.environ,{'GITHUB_RUN_ID':'999','GITHUB_RUN_ATTEMPT':'1'}):
        return module.main()

class Backup:
    def __init__(self,extra=()):
        self.values={p:((ROOT/p).read_bytes(),stat.S_IMODE((ROOT/p).stat().st_mode)) if (ROOT/p).exists() else None for p in (*OWNED,*extra)}
        self.index=subprocess.check_output(['git','ls-files','--stage','-z'],cwd=ROOT)
    def restore(self):
        for relative,value in self.values.items():
            path=ROOT/relative
            if value is None:path.unlink(missing_ok=True)
            else:path.write_bytes(value[0]);path.chmod(value[1])
        assert subprocess.check_output(['git','ls-files','--stage','-z'],cwd=ROOT)==self.index
        for relative,value in self.values.items():
            path=ROOT/relative
            assert not path.exists() if value is None else (path.read_bytes(),stat.S_IMODE(path.stat().st_mode))==value

if __name__=='__main__':
    sys.exit(freeze_cli(sys.argv[1],pathlib.Path(sys.argv[2]),pathlib.Path(sys.argv[3])))


def synthetic_cli(command, *, nomount_head=None, **kwargs):
    """Real CLI and mutations with explicitly synthetic remote freshness only."""
    bootstrap = """import sys, importlib, pathlib
from unittest import mock
from tests import official_freshness_fixture as f
from tests import refresh_lifecycle_fixture as lifecycle
head = sys.argv[1] or None
sys.argv = sys.argv[2:]
module = importlib.import_module(pathlib.Path(sys.argv[0]).stem)
with lifecycle.nomount_observation(module, head), mock.patch.object(f.proof, 'verify_remote', side_effect=f.remote), mock.patch.object(lifecycle.a15.refresh_source_contract, 'reprove_droidspaces'):
    sys.exit(module.main())
"""
    return subprocess.run([command[0], '-c', bootstrap, nomount_head or '', *command[1:]], **kwargs)
