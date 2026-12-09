"""Canonical recorded NoMount observations shared by discovery and package tests."""
import contextlib
import copy
import pathlib
import json
import shutil
import sys
import unittest
from unittest import mock
from tests import _disk_scratch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
from tools import nomount_refresh as refresh
def approved_snapshot_pair():
    """Identity from the approved 2026-10-11 source-only review, not a live pin."""
    name = "NoMount-v2.1.0-dev-64478a3-534"
    digest = "c0d2407556c87464f9c0b5a3c1cddb42ed792e8cb672aee2d1f5c83fd267822e"
    return {
        "schema_version": 3, "repository": "https://github.com/maxsteeel/nomount.git",
        "source_ref": "refs/heads/dev", "commit": refresh.APPROVED_COMMIT,
        "kernel_source_tree": "f51a6bf845719e0160e0ef54c7e6e1f3f1821c83",
        "module_artifact_name": name, "module_asset_path": f"resources/nomount/{name}.zip",
        "module_asset_url": f"https://nightly.link/maxsteeel/nomount/actions/runs/38119787363/{name}.zip",
        "module_asset_sha256": digest, "module_asset_size": 260903,
        "module_properties": {"id": "nomount", "metamodule": "true",
                              "version": "v2.1.0 (534-64478a3-dev)", "versionCode": "534"},
        "module_build": {"run_id": 38119787363, "artifact_id": 11694089043,
                         "run_url": "https://github.com/maxsteeel/nomount/actions/runs/38119787363",
                         "head_sha": refresh.APPROVED_COMMIT, "head_branch": "dev", "conclusion": "success",
                         "workflow_path": ".github/workflows/build.yml", "workflow_name": "build module",
                         "artifact_digest": "sha256:" + digest},
    }


class SnapshotFixture:
    def setUp(self):
        super().setUp()
        self.pair = approved_snapshot_pair()
        self.observed_head = refresh.CROWDIN_HEAD
        # Actual root mode/object inventory observed for the approved snapshot.
        rows = """100644 dfe0770424b2a19faf507a501ebfc23be8f54e7b .gitattributes
040000 b95cc80feb77a3efffb2e3244dfc114fde9e4773 .github
100644 7068dc1bf644b4fad878a78108ee7ddb7a907cd4 .gitignore
100644 f288702d2fa16d3cdf0035b15a9fcbc552cd88e7 LICENSE
100644 8d84b7acc9a637f9fb4ab8ac35dc1722468be538 README.md
040000 ed081277d93d369bd5d83d6e8eb2b6dd491b465e assets
040000 313bd0e099bbe0f739bccb49dd90236ae92b93db kernel
040000 9ed430c99f6a757827d67ff9380ac247cb1a0cbc module
040000 193dedc8a499c7dac5debf1fe821de88870a2828 userspace"""
        entries = [dict(mode=mode, sha=sha, path=path, type="tree" if mode == "040000" else "blob")
                   for mode, sha, path in (row.split() for row in rows.splitlines())]
        self.responses = {}
        for sha, tree in ((refresh.APPROVED_COMMIT, refresh.SNAPSHOT_FRESHNESS["consumed_tree"]),
                          (refresh.CROWDIN_HEAD, refresh.SNAPSHOT_FRESHNESS["observed_tree"])):
            self.responses["git/commits/" + sha] = dict(sha=sha, tree={"sha": tree},
                                                       parents=[{"sha": refresh.APPROVED_COMMIT}])
            self.responses["git/trees/" + tree] = dict(sha=tree, truncated=False, tree=copy.deepcopy(entries))
        self.after = self.responses["git/trees/" + refresh.SNAPSHOT_FRESHNESS["observed_tree"]]
        self.after["tree"].append(dict(path="crowdin.yml", mode="100644", type="blob",
                                       sha="f4ae1db39a483741591450c66ed001ab90818c27"))
        self.run = {"id": refresh.APPROVED_RUN, "head_sha": refresh.APPROVED_COMMIT, "head_branch": "dev",
                    "event": "push", "status": "completed", "conclusion": "success", "name": "build module",
                    "path": ".github/workflows/build.yml", "repository": {"full_name": "maxsteeel/nomount"},
                    "head_repository": {"full_name": "maxsteeel/nomount"}}
        self.artifact = {"id": self.pair["module_build"]["artifact_id"], "name": self.pair["module_artifact_name"],
                         "expired": False, "digest": "sha256:" + self.pair["module_asset_sha256"],
                         "size_in_bytes": self.pair["module_asset_size"],
                         "workflow_run": {"id": refresh.APPROVED_RUN, "head_sha": refresh.APPROVED_COMMIT, "head_branch": "dev"}}
        patch = mock.patch.object(refresh, "api", side_effect=self.api)
        self.api_mock = patch.start()
        self.api_mock._nomount_observation = self
        self.addCleanup(patch.stop)

    def api(self, path):
        if path == f"actions/runs/{refresh.APPROVED_RUN}":
            return self.run
        if path == f"actions/runs/{refresh.APPROVED_RUN}/artifacts?per_page=100":
            return {"total_count": 1, "artifacts": [self.artifact]}
        return self.responses[path]


class SnapshotObservation(SnapshotFixture, unittest.TestCase):
    """Recorded observation owner with cleanup, without regression test methods."""

    def setUp(self, pair=None):
        pair = refresh.contract.load_contract(refresh.contract.CONTRACT_PATH) if pair is None else pair
        head = pair.get('commit')
        reviewed = (refresh.contract.reviewed_source_rewrite(head)['new']
                    if head in refresh.contract.REVIEWED_REWRITES else None)
        if pair not in (approved_snapshot_pair(), reviewed):
            raise ValueError('unknown or malformed recorded NoMount pair')
        super().setUp()
        if pair == reviewed:
            self.pair = copy.deepcopy(reviewed)
            self.observed_head = reviewed['commit']
            record = refresh.contract.REVIEWED_REWRITES[head][0]
            self.responses = json.loads((pathlib.Path(__file__).resolve().parent /
                'fixtures' / (record.stem + '-api.json')).read_text())

    def api(self, path):
        if self.pair['commit'] in refresh.contract.REVIEWED_REWRITES:
            return self.responses[path]
        return super().api(path)


def producer_modules(module):
    names = {'refresh_android12_components.py', 'refresh_android15_6_6_components.py'}
    return {module, *(item for item in tuple(sys.modules.values())
                     if item is not None and pathlib.Path(getattr(item, '__file__', '') or '').name in names)}


def own_nomount_pair(test, module, workspace):
    """Borrow an enclosing pair, then own its bytes across all producer imports."""
    modules = producer_modules(module)
    canonical = pathlib.Path(__file__).resolve().parents[1]
    active = [item.NOMOUNT_CONTRACT for item in modules
              if item.NOMOUNT_CONTRACT != canonical / '.github/config/nomount.json' and item.NOMOUNT_CONTRACT.is_file()]
    source = active[0] if active else (module.NOMOUNT_CONTRACT if module.NOMOUNT_CONTRACT.is_file() else canonical / '.github/config/nomount.json')
    pair = json.loads(source.read_bytes())
    observation = module.nomount_refresh.api.__dict__.get('_nomount_observation') or getattr(getattr(module.nomount_refresh.api, 'side_effect', None), '__self__', None)
    if isinstance(observation, SnapshotFixture):
        pair = observation.pair
    destination = workspace / '.github/config/nomount.json'
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(pair))
    asset = workspace / pair['module_asset_path']
    asset.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(observation, SnapshotFixture) and hasattr(observation, 'payload'):
        asset.write_bytes(observation.payload)
    else:
        candidate = source.resolve().parents[2] / pair['module_asset_path']
        download = source.resolve().parents[2] / pathlib.PurePosixPath(pair['module_asset_path']).name
        selected = candidate if candidate.is_file() else download if download.is_file() else module_asset(pair)
        refresh.contract.verify_module_asset(pair, selected)
        shutil.copyfile(selected, asset)
    for patch in (mock.patch.object(refresh.contract, 'CONTRACT_PATH', destination),
                  mock.patch.dict(__import__('os').environ, GKI_NOMOUNT_CACHE_DIR=str(asset.parent))):
        patch.start()
        test.addCleanup(patch.stop)
    for item in modules:
        patch = mock.patch.object(item, 'NOMOUNT_CONTRACT', destination)
        patch.start()
        test.addCleanup(patch.stop)
    return pair


@contextlib.contextmanager
def recorded_nomount_owner(module, workspace, pair):
    """Explicit synthetic owner of a known recording and its exact vendored bytes."""
    observation = SnapshotObservation()
    owner = unittest.TestCase()
    try:
        observation.setUp(pair)
        canonical = pathlib.Path(__file__).resolve().parents[1]
        observation.payload = module_asset(pair).read_bytes()
        own_nomount_pair(owner, module, workspace)
        refresh.contract.verify_module_asset(pair, workspace / pair["module_asset_path"])
        with nomount_observation(module):
            yield observation
    finally:
        owner.doCleanups()
        observation.doCleanups()


@contextlib.contextmanager
def nomount_observation(module, head=None):
    """Reuse the enclosing observation and keep its pair/artifact ownership."""
    observation = module.nomount_refresh.api.__dict__.get('_nomount_observation') or getattr(getattr(module.nomount_refresh.api, 'side_effect', None), '__self__', None)
    owned = not isinstance(observation, SnapshotFixture)
    if owned:
        observation = SnapshotObservation()
        observation.setUp(module.nomount_identity())
    original_remote = module.ls_remote
    def remote(url, ref):
        if (url, ref) == (observation.pair['repository'], observation.pair['source_ref']):
            return head if head is not None else observation.observed_head
        return original_remote(url, ref)
    try:
        with mock.patch.object(module.nomount_refresh, 'api', side_effect=observation.api) as api_mock, \
                mock.patch.object(module, 'ls_remote', side_effect=remote):
            api_mock._nomount_observation = observation
            yield observation
    finally:
        if owned:
            observation.doCleanups()


def required_asset(variable, pair, directory=False):
    """Explicitly supplied test artifact; a missing one names the exact upstream file."""
    import os
    name = pathlib.PurePosixPath(pair['module_asset_path']).name
    value = os.environ.get(variable)
    path = (pathlib.Path(value) / name if directory else pathlib.Path(value)) if value else None
    if path is None or not path.is_file():
        holder = 'a directory holding' if directory else 'the path of'
        raise RuntimeError(
            f'NoMount test artifact {name} is unavailable: set {variable} to {holder} '
            f'the upstream ZIP {pair["module_asset_url"]} ({pair["module_asset_size"]} bytes, '
            f'SHA-256 {pair["module_asset_sha256"]}); see BUILDING.md, Running the tests')
    return path


def module_asset(pair):
    """Verify an explicitly supplied upstream test artifact, including historical pairs."""
    refresh.contract.validate_contract(pair)
    path = required_asset('GKI_TEST_NOMOUNT_ASSET_DIR', pair, directory=True)
    refresh.contract.verify_module_asset(pair, path)
    return path


def bind_module_cache(test, workspace):
    """Bind production cache checks to this fixture's exact contract and verified bytes."""
    import os
    path = workspace / '.github/config/nomount.json'
    pair = json.loads(path.read_text())
    asset = workspace / pair['module_asset_path']
    if not asset.is_file():
        asset.parent.mkdir(parents=True, exist_ok=True)
        download = workspace / pathlib.PurePosixPath(pair['module_asset_path']).name
        source = download if download.is_file() else module_asset(pair)
        refresh.contract.verify_module_asset(pair, source)
        shutil.copyfile(source, asset)
    for patch in (mock.patch.object(refresh.contract, 'CONTRACT_PATH', path),
                  mock.patch.dict(os.environ, GKI_NOMOUNT_CACHE_DIR=str(asset.parent))):
        patch.start()
        test.addCleanup(patch.stop)
    return asset
