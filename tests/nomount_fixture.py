"""Canonical recorded NoMount observations shared by discovery and package tests."""
import contextlib
import copy
import pathlib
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
        self.addCleanup(patch.stop)

    def api(self, path):
        if path == f"actions/runs/{refresh.APPROVED_RUN}":
            return self.run
        if path == f"actions/runs/{refresh.APPROVED_RUN}/artifacts?per_page=100":
            return {"total_count": 1, "artifacts": [self.artifact]}
        return self.responses[path]


class SnapshotObservation(SnapshotFixture, unittest.TestCase):
    """Recorded observation owner with cleanup, without regression test methods."""


@contextlib.contextmanager
def nomount_observation(module, head=None):
    """Local recorded API/ref observations; all production proof checks still run."""
    observation = SnapshotObservation()
    observation.setUp()
    def remote(url, ref):
        assert (url, ref) == (observation.pair['repository'], observation.pair['source_ref'])
        return head if head is not None else module.nomount_refresh.CROWDIN_HEAD
    try:
        with mock.patch.object(module, 'ls_remote', side_effect=remote):
            yield observation
    finally:
        observation.doCleanups()
