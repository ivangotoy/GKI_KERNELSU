"""Shared real Baka producer fixtures; transport and calibration observations are synthetic."""
import copy
import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from tests import _disk_scratch
from tests.nomount_fixture import own_nomount_pair
from tools import refresh_android12_components as a12
from tools import refresh_android15_6_6_components as a15
from tools import bakasu_contract as baka
from tools import bakasu_workflow as workflow
from tools import gki_6_6_contract as gki
ROOT = Path(__file__).resolve().parents[1]
H = lambda c: c * 40

def historical_build():
    text = (ROOT / 'build-gki-5.10.sh').read_text()
    identity = baka.identity()
    for key, value in (('KERNELSU_COMMIT', identity['commit']),
                       ('EXPECTED_KERNELSU_VERSION', str(identity['version'])),
                       ('KERNELSU_TAG', identity['tag'])):
        text = a12.replace_assignment(text, key, a12.one_assignment(text, key), value)
    return text


def historical_profile():
    data = json.loads((ROOT / workflow.PROFILE).read_text())
    data['kernelsu_identity'] = baka.identity()
    data['dependencies']['bakasu'] = baka.identity()['commit']
    data['candidate_calibration'] = a15.pending_calibration()
    return data


def historical_workspace(root):
    """Own historical root inputs alongside historical source fixtures."""
    (root / 'build-gki-5.10.sh').write_text(historical_build())
    profile = root / workflow.PROFILE
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.write_text(json.dumps(historical_profile()))
    for name in ('susfs-patches.json', 'nomount.json'):
        shutil.copyfile(ROOT / '.github/config' / name, profile.parent / name)
    record = root / 'reproducibility/android15-6.6-bakasu.json'
    record.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / 'reproducibility/android15-6.6-bakasu.json', record)
    return root


def historical_git_environment(root):
    """Supply only the owned workspace's synthetic HEAD transport observation."""
    bin_dir = root / 'fixture-bin'
    bin_dir.mkdir(exist_ok=True)
    git = shutil.which('git')
    wrapper = bin_dir / 'git'
    wrapper.write_text(f'''#!{sys.executable}
import os
import sys
if sys.argv[1:] == ['-C', {str(root)!r}, 'rev-parse', 'HEAD']:
    print({'b' * 40!r})
else:
    os.execv({git!r}, [{git!r}, *sys.argv[1:]])
''')
    wrapper.chmod(0o755)
    return dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ['PATH'])

def nomount_transition(pair):
    from tests.refresh_lifecycle_fixture import nomount_transition as transition
    return transition(pair)

def droidspaces_evidence(*args, **kwargs):
    from tests.refresh_lifecycle_fixture import droidspaces_evidence as evidence
    return evidence(*args, **kwargs)

class Android12Fixture:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"])
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.build = self.root / "build-gki-5.10.sh"
        self.validator = self.root / "tests/validate-host-build.sh"
        self.validator.parent.mkdir()
        shutil.copyfile(ROOT / "build-gki-5.10.sh", self.build)
        shutil.copyfile(ROOT / "tests/validate-host-build.sh", self.validator)
        self.text = self.build.read_text()
        # Producer lifecycle tests own their historical starting root. An outer
        # applied-input shell may select a newer root without changing this
        # fixture's source transport or its explicit historical expectations.
        historical = baka.identity()
        for name, value in (('KERNELSU_COMMIT', historical['commit']),
                            ('EXPECTED_KERNELSU_VERSION', str(historical['version'])),
                            ('KERNELSU_TAG', historical['tag'])):
            self.text = a12.replace_assignment(self.text, name,
                a12.one_assignment(self.text, name), value)
        self.build.write_text(self.text)
        manifest = a12.resolved_manifest_identity(self.text)["path"]
        (self.root / manifest).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / manifest, self.root / manifest)
        pair = own_nomount_pair(self, a12, self.root)
        # Nested fixtures may borrow a different pair from an enclosing lifecycle.
        # Keep pending test inputs bound to that owned pair before discovery.
        if all(a12.one_assignment(self.text, key) == '0' * 64 for key in
               ('EXPECTED_NORMAL_IMAGE_SHA256', 'EXPECTED_NORMALIZED_CONFIG_SHA256')):
            self.text = a12.replace_assignment(self.text, 'CONFIG_HASH_CALIBRATION_SOURCE',
                a12.one_assignment(self.text, 'CONFIG_HASH_CALIBRATION_SOURCE'),
                a12.pending_calibration_source(self.text, nomount_pair=pair))
            self.build.write_text(self.text)
            self.validator.write_text(a12.sync_integrity_hashes(self.text, self.validator.read_text()))
        shutil.copyfile(ROOT / ".github/config/susfs-patches.json",
                        self.root / ".github/config/susfs-patches.json")
        self.plan_path = self.root / "reproducibility/latest-component-refresh.json"
        self.plan_path.parent.mkdir()
        self.approval = self.plan_path.with_name("latest-component-refresh-approval.json")
        self.output = self.root / "plan.json"
        self.base = H("a")
        self.head = H("c")
        self.component = H("d")
        self.queries = []
        self.patch(a12, "NOMOUNT_CONTRACT", self.root / ".github/config/nomount.json")
        self.patch(a12, "ls_remote", self.remote)
        self.patch(a12, "remote_tag_ref_identity", lambda *a: (
            a12.one_assignment(self.text, "PATCHLEVEL_BASELINE_TAG_OBJECT"),
            a12.one_assignment(self.text, "PATCHLEVEL_BASELINE_PEELED_COMMIT")))
        self.patch(a12, "fetch_audit_repository", lambda *a: None)
        self.patch(a12, "fetch_source_audit_repository", lambda *a: None)
        self.patch(a12, "git_text", self.git_text)
        self.patch(a12.nomount_refresh, "discover", lambda *a: nomount_transition(pair))
        self.patch(a12.nomount_refresh, "assert_transition_live", lambda *a: None)
        self.patch(a12.nomount_refresh, "reprove_snapshot", lambda *a: None)
        self.patch(a12.refresh_source_contract, "audit", self.audit)
        self.patch(a12.refresh_source_contract, "blob", self.blob)
        real_run = a12.run
        def run(command, **kw):
            if command[:2] == ["git", "-C"]:
                value = str(self.root) if command[-1] == "--show-toplevel" else self.base
                return subprocess.CompletedProcess(command, 0, (value+"\n").encode(), b"")
            return real_run(command, **kw)
        self.patch(a12, "run", run)
        install_root_transport(self, a12)


    def patch(self, obj, name, value):
        patch = mock.patch.object(obj, name, value)
        patch.start()
        self.addCleanup(patch.stop)


    def remote(self, url, ref):
        self.queries.append((url, ref))
        if url == a12.COMMON_URL: return self.head
        if url == a12.MANIFEST_URL: return a12.one_assignment(self.text, "MANIFEST_HEAD")
        for name, item in a12.COMPONENTS.items():
            if url == item["url"]:
                return self.component if name == "ANYKERNEL_COMMIT" else a12.one_assignment(self.text, name)
        raise AssertionError((url, ref))


    def git_text(self, repo, *args):
        if repo.name == "source-common.git":
            if args[0] == "merge-base": return a12.one_assignment(self.text, "SELECTED_HEAD_COMMIT")
            if args[0] == "rev-list": return "1" if args[-1].endswith(self.head) else "0"
            if args == ("show", f"{self.head}:Makefile"):
                return f'VERSION = 5\nPATCHLEVEL = 10\nSUBLEVEL = {int(a12.one_assignment(self.text, "SUBLEVEL"))+1}\nEXTRAVERSION =\n'
            if "--format=%ct" in args: return a12.one_assignment(self.text, "FIXED_SOURCE_DATE_EPOCH")
            if "--format=%cI" in args: return a12.source_timestamp_identity(self.text)["source_date_iso8601"]
        if args[0] == "rev-parse": return H("2") if self.component in args[1] else H("1")
        if args[0] == "log": return "deterministic upstream fixture"
        if args[0] == "diff": return "M\tREADME.md" if self.component in args else ""
        if args[0] == "rev-list": return "1" if args[-1].endswith(self.component) else "0"
        raise AssertionError(args)


    def blob(self, repo, commit, path):
        return root_blob(repo, commit, path)


    def audit(self, workspace, repositories, parts, family, audit):
        self.assertEqual(family, "android12-5.10")
        self.assertEqual(set(repositories), set(a12.COMPONENTS))
        return {"fixture": "non-root source transport"}


    def discover(self, name="audit"):
        real = subprocess.run
        def ancestor(command, **kw):
            if "--is-ancestor" in command: return subprocess.CompletedProcess(command, 0)
            return real(command, **kw)
        with mock.patch.object(subprocess, "run", ancestor):
            return a12.discover(self.build, self.root / name, self.output)


    def apply(self):
        plan = self.discover()
        self.assertTrue(a12.apply_plan(self.build, self.validator, self.plan_path, self.approval, plan))
        return plan


    def calibration(self, plan):
        text = self.build.read_text()
        data = dict(schema_version=1, kind="android12-gki-calibration", **a12.plan_root_binding(plan),
                    host_contract=a12.current_host_contract(text),
                    root_pin_integrity=dict(schema_version=1, policy="frozen-immutable-pins",
                        identity=plan["kernelsu"], phases=["pre_build", "post_compile", "pre_package"]),
                    candidate_repository_commit=H("b"), base_repository_commit=plan["base_repository_commit"],
                    refresh_plan_sha256=a12.sha256_bytes(self.plan_path.read_bytes()),
                    forgejo_run_id=123, forgejo_run_attempt=1,
                    freshness=dict(pre_build="passed", post_compile="passed", pre_package="passed"),
                    terminal_reason="calibration-sentinel", publishable=False,
                    kernel_release=a12.one_assignment(text, "EXPECTED_KERNEL_RELEASE"),
                    selected_source=a12.selected_source_identity(text),
                    resolved_manifest=a12.resolved_manifest_identity(text),
                    susfs_patches=plan["susfs_patches"], nomount=a12.nomount_identity(),
                    toolchain=dict(name=a12.one_assignment(text, "TOOLCHAIN_NAME"),
                                   version=a12.one_assignment(text, "TOOLCHAIN_CLANG_VERSION")),
                    hashes=dict(normal_image_sha256="e"*64, normalized_config_sha256="f"*64))
        result = self.root / "SYNTHETIC-calibration.json"
        result.write_text(json.dumps(data))
        return result


    def freeze(self, result, digest=None):
        a12.freeze_calibration(self.build, self.validator, result,
            f"forgejo-refresh-run-123-commit-{H('b')}", plan_path=self.plan_path,
            approval_path=self.approval, approving_actor="fixture", repository_commit=H("b"),
            run_id="123", run_attempt="1",
            expected_plan_sha256=digest or a12.sha256_bytes(self.plan_path.read_bytes()))



class Android15Fixture:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = self.root / workflow.PROFILE
        self.cfg.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / workflow.PROFILE, self.cfg)
        shutil.copyfile(ROOT / ".github/config/susfs-patches.json", self.cfg.parent / "susfs-patches.json")
        self.data = json.loads(self.cfg.read_text())
        self.data['kernelsu_identity'] = baka.identity()
        self.data['dependencies']['bakasu'] = baka.identity()['commit']
        self.data['candidate_calibration'] = a15.pending_calibration()
        self.cfg.write_text(json.dumps(self.data))
        manifest = self.data['resolved_manifest']['path']
        (self.root / manifest).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / manifest, self.root / manifest)
        pair = own_nomount_pair(self, a15, self.root)
        shutil.copyfile(ROOT / ".github/config/susfs-patches.json",
                        self.root / ".github/config/susfs-patches.json")
        self.plan_path = self.root / workflow.PLAN
        self.plan_path.parent.mkdir()
        self.output = self.root / 'plan.json'
        self.new_head = H('c')
        self.new_component = H('d')
        self.remote_queries = []
        self.patch(a15, 'NOMOUNT_CONTRACT', self.root / '.github/config/nomount.json')
        self.patch(a15, 'ls_remote', self.remote)
        self.patch(a15, 'fetch_audit_repository', lambda *a: None)
        self.patch(a15, 'fetch_source_audit_repository', lambda *a: None)
        self.patch(a15, 'git_text', self.git_text)
        self.patch(a15.nomount_refresh, 'discover', lambda *a: nomount_transition(pair))
        self.patch(a15.nomount_refresh, 'assert_transition_live', lambda *a: None)
        self.patch(a15.nomount_refresh, 'reprove_snapshot', lambda *a: None)
        self.patch(a15.refresh_source_contract, 'audit', self.source_audit)
        self.patch(a15.refresh_source_contract, 'reprove_droidspaces', lambda *a: None)
        # Transport fixture feeds real Baka hash/transform validation.
        self.patch(a15.refresh_source_contract, 'blob', self.blob)
        real_run = a15.run
        def run(command, **kwargs):
            if command[:2] == ['git', '-C']:
                value = str(self.root) if command[-1] == '--show-toplevel' else H('a')
                return subprocess.CompletedProcess(command, 0, (value+'\n').encode(), b'')
            return real_run(command, **kwargs)
        self.patch(a15, 'run', run)
        install_root_transport(self, a15)


    def patch(self, obj, name, value):
        patch = mock.patch.object(obj, name, value)
        patch.start(); self.addCleanup(patch.stop)


    def remote(self, url, ref):
        self.remote_queries.append((url, ref))
        if url == a15.COMMON_URL: return self.new_head
        if url == a15.MANIFEST_URL: return self.data['manifest_head']
        for name, meta in a15.COMPONENTS.items():
            if url == meta['url']:
                return self.new_component if name == 'anykernel3' else self.data['dependencies'][name]
        raise AssertionError((url, ref))


    def git_text(self, repository, *args):
        if repository.name == 'source-common.git':
            if args[0] == 'merge-base': return self.data['selected_head_commit']
            if args[0] == 'rev-list': return '1' if args[-1].endswith(self.new_head) else '0'
            if args == ('show', f'{self.new_head}:Makefile'):
                return f'VERSION = 6\nPATCHLEVEL = 6\nSUBLEVEL = {self.data["sublevel"]+1}\nEXTRAVERSION =\n'
            if '--format=%ct' in args: return str(self.data['source_date_epoch'])
            if '--format=%cI' in args: return self.data['source_date_iso8601']
        if args[0] == 'rev-parse': return H('1') if self.new_component not in args[1] else H('2')
        if args[0] == 'log': return 'deterministic upstream fixture'
        if args[0] == 'diff': return 'M\tREADME.md' if self.new_component in args and args[-2] != args[-1] else ''
        if args[0] == 'rev-list': return '1' if args[-1].endswith(self.new_component) and len(set(args[-1].split('..'))) == 2 else '0'
        raise AssertionError(args)


    def blob(self, repo, commit, path):
        return root_blob(repo, commit, path)


    def source_audit(self, workspace, repos, parts, family, audit):
        self.assertEqual(family, 'android15-6.6')
        return {a15.refresh_source_contract.DROIDSPACES_FIELD:
                droidspaces_evidence(parts['droidspaces'], self.data['droidspaces_contract'])}


    def discover(self):
        # Model the ancestry transport only; relation_for still evaluates actual counts/trees.
        real = subprocess.run
        def ancestor(command, **kw):
            if command[0] == 'git' and '--is-ancestor' in command:
                return subprocess.CompletedProcess(command, 0)
            return real(command, **kw)
        with mock.patch.object(subprocess, 'run', ancestor):
            return a15.discover(self.cfg, self.root / 'audit', self.output)


    def apply(self):
        plan = self.discover()
        self.assertTrue(a15.apply_plan(self.cfg, self.plan_path, plan))
        return plan, json.loads(self.cfg.read_text())


    def calibration(self, profile):
        source = Path(tempfile.mkdtemp(dir=self.root, prefix='calibration-source-'))
        phases = {'schema_version': 1, 'policy': 'frozen-immutable-pins',
                  'identity': profile['kernelsu_identity'], 'phases': ['pre_build','post_compile','pre_package']}
        (source / 'bakasu-pin-integrity.json').write_text(json.dumps(phases))
        selection = baka.active_selection(self.root, 'android15')
        source_git = None
        if selection is not None and 'modes' in selection['source']:
            from tests import test_susfs_current_pair as retained
            from tests.test_android15_bakasu_expanded import data as expanded_data
            from tools import susfs_read_context
            inputs = next((data for data in (expanded_data(), retained.current_android15_data())
                           if (data['susfs_commit'], data['common_commit']) ==
                           (profile['dependencies']['susfs'], profile['selected_head_commit'])), None)
            if inputs is None or inputs['source'] != selection['source']:
                raise ValueError('shared calibration requires an exact retained expanded source tuple')
            selected, commits, source_git = retained.fixture(source, inputs)
            with mock.patch.object(subprocess, 'check_output', side_effect=source_git):
                susfs_read_context.integrate(source, *commits, source=selected, family='android15')
                susfs_read_context.verify(source, *commits, source=selected, family='android15')
        elif selection is not None:
            for name, raw in selection['source']['files'].items():
                path = source / 'kernel/BakaSU' / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(raw)
            a15.bakasu_source.apply(source / 'kernel/BakaSU', source=selection['source'])
        (source / 'bakasu-source.json').write_text(json.dumps(a15.source_proof(selection)))
        inventory = self.root / 'inventory.json'
        inventory.write_text(json.dumps({'config_sha256': 'e'*64, 'build_identity':
            gki.observed_build_identity(profile, profile['build_identity']['kernel_release'],
                                       gki.wild_build_epoch(profile), H('a'))}))
        image = self.root / 'Image.fixture'; image.write_bytes(b'NOT A KERNEL: synthetic calibration fixture')
        result = self.root / 'calibration.fixture.json'
        original_output = subprocess.check_output
        def transport(command, **kwargs):
            if command == ['git', '-C', str(self.root), 'rev-parse', 'HEAD']:
                return H('a')
            return (source_git or original_output)(command, **kwargs)
        with mock.patch.dict(os.environ, GKI_REFRESH_PLAN_FILE=str(self.plan_path),
                             GKI_REFRESH_PLAN_SHA256=a15.sha256_bytes(self.plan_path.read_bytes()),
                             GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1'), \
             mock.patch.object(workflow.subprocess, 'check_output', side_effect=transport):
            workflow.emit(self.root, source, inventory, image, result)
        return result




def unchanged_plan(family):
    fixture_type = Android12Fixture if family == 'a12' else Android15Fixture
    class Fixture(fixture_type, unittest.TestCase): pass
    fixture = Fixture()
    fixture.setUp()
    try:
        module = a12 if family == 'a12' else a15
        if family == 'a12':
            fixture.head = module.one_assignment(fixture.text, 'SELECTED_HEAD_COMMIT')
            fixture.component = module.one_assignment(fixture.text, 'ANYKERNEL_COMMIT')
        else:
            fixture.new_head = fixture.data['selected_head_commit']
            fixture.new_component = fixture.data['dependencies']['anykernel3']
        fixture.patch(module, 'git_text', lambda repo, *args: H('1') if args[0] == 'rev-parse'
                      else 'unchanged fixture' if args[0] == 'log' else '0' if args[0] == 'rev-list' else '')
        return fixture.discover()
    finally:
        fixture.doCleanups()

def producer(test, family, *, unchanged=False):
    fixture_type = Android12Fixture if family == 'a12' else Android15Fixture
    class Fixture(fixture_type, unittest.TestCase): pass
    fixture = Fixture()
    fixture.setUp()
    test.addCleanup(fixture.doCleanups)
    if unchanged:
        module = a12 if family == 'a12' else a15
        if family == 'a12':
            fixture.head = module.one_assignment(fixture.text, 'SELECTED_HEAD_COMMIT')
            fixture.component = module.one_assignment(fixture.text, 'ANYKERNEL_COMMIT')
        else:
            fixture.new_head = fixture.data['selected_head_commit']
            fixture.new_component = fixture.data['dependencies']['anykernel3']
        fixture.patch(module, 'git_text', lambda repo, *args: H('1') if args[0] == 'rev-parse'
                      else 'unchanged fixture' if args[0] == 'log' else '0' if args[0] == 'rev-list' else '')
    return fixture


def root_blob(repository, commit, path):
    from tests.bakasu_source_fixture import CANDIDATE_FIXTURE
    fixture = ROOT / 'tests/fixtures/bakasu-9097b1a1' / path
    # These additional historical files are unused by the historical ABI check;
    # synthetic fixture bytes are never represented as upstream Git evidence.
    if not fixture.exists() and path in ('kernel/selinux/rules.c', 'kernel/include/ksu.h'):
        fixture = CANDIDATE_FIXTURE / path
    raw = (json.loads(fixture.with_suffix('.c.json').read_text()).encode()
           if path == 'kernel/runtime/ksud_integration.c' else fixture.read_bytes())
    return raw, dict(commit=commit, path=path, mode='100644', sha256=a12.sha256_bytes(raw))


def install_root_transport(fixture, module):
    """Synthetic Git observations only; execute the actual source snapshot validator."""
    fixture.root_source = None
    original_blob = fixture.blob
    def blob(repo, commit, path):
        if fixture.root_source is None:
            return original_blob(repo, commit, path)
        raw = fixture.root_source['files'][path].encode()
        return raw, dict(commit=commit, path=path, mode='100644', sha256=module.sha256_bytes(raw))
    fixture.patch(module.refresh_source_contract, 'blob', blob)
    def discover(old, family, audit, *transport):
        source = fixture.root_source
        selected = (dict(commit=a12.bakasu_source.COMMIT, commit_count=a12.bakasu_source.COMMIT_COUNT,
                         tag=a12.bakasu_source.TAG, tag_commit=a12.bakasu_source.TAG_COMMIT)
                    if source is None else source['identity'])
        def git(repository, *args):
            if args[0] == 'show':
                revision, name = args[1].split(':', 1)
                assert revision == selected['commit']
                return source['files'][name]
            if args[0] == 'ls-tree':
                import hashlib
                name = args[-1]; raw = source['files'][name].encode()
                oid = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
                return f'120000 blob {oid}\t{name}'
            if args == ('rev-parse', '--is-shallow-repository'): return 'false'
            if args == ('rev-parse', 'refs/audit/live^{commit}'): return selected['commit']
            if args[0] == 'rev-parse' and args[1].startswith('refs/tags/'): return selected['tag_commit']
            if args[0] == 'rev-parse': return old
            if args[0] == 'merge-base': return args[1]
            if args[0] == 'rev-list': return str(selected['commit_count'])
            if args[0] == 'describe': return selected['tag']
            raise AssertionError(args)
        return module.refresh_source_contract.bakasu_snapshot(audit / 'fixture.git', old,
            selected['commit'], family, git, audit)
    fixture.patch(module.refresh_source_contract, 'discover_bakasu', discover)


def frozen_workspace(workspace, family, *, plan=None, pair=None, asset=None,
                     candidate=H('b'), hashes=None, candidate_inputs=None):
    """Produce isolated consumer inputs through real apply and freeze, never Git writes.

    Caller-supplied hashes describe synthetic test payloads, not build evidence.
    Transport substitutions have the same lifetime as the producer fixture.
    """
    fixture_type = Android12Fixture if family == 'a12' else Android15Fixture
    class Fixture(fixture_type, unittest.TestCase): pass
    fixture = Fixture()
    fixture.setUp()
    module = a12 if family == 'a12' else a15
    try:
        if pair is not None:
            (fixture.root / '.github/config/nomount.json').write_text(json.dumps(pair))
            destination = fixture.root / pair['module_asset_path']
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(asset)
            fixture.patch(module.nomount_refresh, 'discover', lambda *args: nomount_transition(pair))
        if plan is None:
            plan = unchanged_plan(family)
        else:
            plan = copy.deepcopy(plan)
        selection = plan.get('root_selection')
        if selection is not None:
            fixture.root_source = selection['source']
            if selection['component']['old'] != baka.identity()['commit']:
                # Consumer plans constructed from an applied candidate own its
                # starting root and source record as well as its resulting plan.
                assert selection['component']['old'] == selection['identity']['commit']
                fixture.plan_path.write_text(json.dumps(plan))
                if family == 'a12':
                    text = fixture.build.read_text()
                    for key, value in (('KERNELSU_COMMIT', selection['identity']['commit']),
                                       ('EXPECTED_KERNELSU_VERSION', str(selection['identity']['version'])),
                                       ('KERNELSU_TAG', selection['identity']['tag'])):
                        text = module.replace_assignment(text, key, module.one_assignment(text, key), value)
                    fixture.build.write_text(text)
                else:
                    data = json.loads(fixture.cfg.read_text())
                    data['kernelsu_identity'] = selection['identity']
                    data['dependencies']['bakasu'] = selection['identity']['commit']
                    fixture.cfg.write_text(json.dumps(data))
        if pair is not None:
            if family == 'a12':
                plan.update(nomount=pair, nomount_transition=nomount_transition(pair))
            else:
                plan['nomount'] = nomount_transition(pair)
        if family == 'a12':
            text = fixture.build.read_text()
            for name in ('EXPECTED_NORMAL_IMAGE_SHA256', 'EXPECTED_NORMALIZED_CONFIG_SHA256'):
                text = module.replace_assignment(text, name, module.one_assignment(text, name), '0' * 64)
            text = module.replace_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE',
                module.one_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE'), module.pending_calibration_source(text))
            fixture.build.write_text(text)
        else:
            data = json.loads(fixture.cfg.read_text())
            data['candidate_calibration'] = module.pending_calibration()
            fixture.cfg.write_text(json.dumps(data))
        # A consumer fixture always obtains a new pending calibration first.
        plan.update(changes_detected=True, calibration_required=True)
        if family == 'a15': plan['recalibration_requested'] = True
        if family == 'a12':
            module.apply_plan(fixture.build, fixture.validator, fixture.plan_path,
                              fixture.approval, plan)
            result_path = fixture.calibration(plan)
        else:
            module.apply_plan(fixture.cfg, fixture.plan_path, plan)
            result_path = fixture.calibration(json.loads(fixture.cfg.read_text()))
        result = json.loads(result_path.read_text())
        result['candidate_repository_commit'] = candidate
        if hashes is not None: result['hashes'] = hashes
        if family == 'a15': result['observed_build_identity']['repository_commit'] = candidate
        result_path.write_text(json.dumps(result))
        if candidate_inputs is not None:
            candidate_inputs['build' if family == 'a12' else 'profile'] = (
                fixture.build if family == 'a12' else fixture.cfg).read_bytes()
        if family == 'a12':
            module.freeze_calibration(fixture.build, fixture.validator, result_path,
                f'forgejo-refresh-run-123-commit-{candidate}', plan_path=fixture.plan_path,
                approval_path=fixture.approval, approving_actor='fixture',
                repository_commit=candidate, run_id='123', run_attempt='1',
                expected_plan_sha256=module.sha256_bytes(fixture.plan_path.read_bytes()))
        else:
            module.freeze_calibration(fixture.cfg, result_path, fixture.plan_path,
                fixture.plan_path.with_name('android15-6.6-component-refresh-approval.json'),
                candidate, '123', '1', 'fixture', module.sha256_bytes(fixture.plan_path.read_bytes()))
        for relative in ('build-gki-5.10.sh', 'tests/validate-host-build.sh', workflow.PROFILE,
                         '.github/config/nomount.json', '.github/config/susfs-patches.json',
                         str(fixture.plan_path.relative_to(fixture.root)),
                         str(fixture.plan_path.relative_to(fixture.root)).replace('.json', '-approval.json'),
                         plan['resolved_manifest']['path'], module.nomount_identity()['module_asset_path']):
            source = fixture.root / relative
            if source.exists():
                target = workspace / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
        return result
    finally:
        fixture.doCleanups()


@contextlib.contextmanager
def root_observation(module, *, selection=None):
    """Substitute root transport while running production hash/transform checks."""
    with mock.patch.object(module, 'fetch_audit_repository', return_value=None), \
            mock.patch.object(module.refresh_source_contract, 'blob', side_effect=root_blob), \
            contextlib.ExitStack() as stack:
        if selection is not None:
            from types import SimpleNamespace
            transport = SimpleNamespace(
                blob=root_blob,
                patch=lambda obj, name, value: stack.enter_context(mock.patch.object(obj, name, value)))
            install_root_transport(transport, module)
            transport.root_source = selection['source']
        yield
