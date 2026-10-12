"""Synthetic real-Git fixtures: no compiled kernels or production calibration."""
import copy
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

try:
    from tests import _disk_scratch
except ModuleNotFoundError:
    import _disk_scratch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
from tools import kernelsu_official_freshness as k
class CanonicalAuthorizationTests(unittest.TestCase):
    def test_exact_rebind_preserves_original_authorization(self):
        authorization = k.reviewed_rewrite()
        original = copy.deepcopy(authorization)
        previous = original.pop("previous_authorization")
        original.update(new=previous["new"], history=previous["history"])
        raw = (json.dumps(original, indent=2, sort_keys=True) + "\n").encode()
        self.assertEqual(k.hashlib.sha256(raw).hexdigest(), previous["sha256"])
        self.assertEqual(previous["sha256"],
                         "3495cf266d435d9d7f95c9a8f0eff25410fdac6111000b86fb309f289a3e1e21")
        old, new = (authorization[side]["proof"] for side in ("old", "new"))
        self.assertEqual(old["sync_commit"], "27f891bfcb2c7d4d399dd2151298f3dec1ae199c")
        self.assertEqual(old["integration"], "9a8d3f03db9bd6d51410a6fd732d1db273692ca6")
        self.assertEqual(new["sync_commit"], "cd4a6b468653fb9640caaf203c05e07609ba5da1")
        self.assertEqual(new["integration"], "956ea0f526fd4e216f8d67844cb61b34a4c49bfe")
        context = {"family": "android15-6.6", "authorization_sha256": k.REWRITE_SHA256,
                   "predecessor": old}
        self.assertEqual(k.validate_rewrite_context(context, new["integration"], new["sync_commit"]),
                         authorization)
        # Archival evidence never authorizes the superseded pair or digest.
        with self.assertRaises(k.FreshnessError):
            k.validate_rewrite_context(context, previous["new"]["proof"]["integration"],
                                       previous["new"]["proof"]["sync_commit"])
        with self.assertRaises(k.FreshnessError):
            k.validate_rewrite_context({**context, "authorization_sha256": previous["sha256"]},
                                       new["integration"], new["sync_commit"])


class OfficialFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="official-proof-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = pathlib.Path(self.temporary.name)
        self.official = self.root / "official.git"
        self.fork = self.root / "fork.git"
        self.git(self.official, "init", "--bare", str(self.official), init=True)
        self.files = {"kernel/setup.sh": ("100755", "setup"),
                      "kernel/Kbuild": ("100644", "Kbuild"),
                      "kernel/include/uapi": ("120000", "../../uapi"),
                      "uapi/feature.h": ("100644", "feature"),
                      "uapi/detail.h": ("120000", "../shared/detail.h"),
                      "shared/detail.h": ("100644", "detail"),
                      "kernel/sub/input.c": ("100644", "input"), "userspace/x": ("100644", "old")}
        self.base = self.commit(self.files)
        self.git(self.official, "update-ref", "refs/heads/dev", self.base)
        self.git(self.official, "update-ref", "refs/tags/v1.0.0", self.base)
        self.git(self.official, "symbolic-ref", "HEAD", "refs/heads/dev")
        subprocess.check_output(["git", "clone", "--bare", str(self.official), str(self.fork)], stderr=subprocess.DEVNULL)
        self.integration = self.commit({**self.files, "kernel/integration.c": ("100644", "integration")}, self.base, repo=self.fork)
        self.git(self.fork, "update-ref", "refs/heads/dev-susfs", self.integration)
        self.head = self.advance("userspace/x", "new")
        self.expected = k.identity(self.official, self.base)

    def git(self, repo, *args, data=None, init=False):
        env = dict(os.environ, GIT_AUTHOR_NAME="fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                   GIT_COMMITTER_NAME="fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid",
                   GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
        cmd = ["git", *([] if init else [f"--git-dir={repo}"]), *args]
        return subprocess.check_output(cmd, input=data, env=env, stderr=subprocess.DEVNULL).decode().strip()

    def commit(self, files, parent=None, repo=None):
        repo = repo or self.official
        def tree(entries):
            groups, lines = {}, []
            for path, (mode, content) in entries.items():
                if "/" in path:
                    directory, tail = path.split("/", 1)
                    groups.setdefault(directory, {})[tail] = (mode, content)
                else:
                    blob = self.git(repo, "hash-object", "-w", "--stdin", data=content.encode())
                    lines.append(f"{mode} blob {blob}\t{path}\n")
            for name, group in groups.items():
                lines.append(f"040000 tree {tree(group)}\t{name}\n")
            return self.git(repo, "mktree", data="".join(sorted(lines)).encode())
        return self.git(repo, "commit-tree", tree(files), *(["-p", parent] if parent else []), data=b"fixture\n")

    def advance(self, path, content, mode="100644", parent=None):
        files = {**self.files, path: (mode, content)}
        head = self.commit(files, parent or self.base)
        self.git(self.official, "update-ref", "refs/heads/dev", head)
        return head

    def verify(self, recorded=None):
        return k.verify_remote(self.integration, self.base, self.expected, recorded,
                               official_url=str(self.official), fork_url=str(self.fork))

    def test_irrelevant_forward_and_next_forward_need_no_new_pin(self):
        first = self.verify()
        self.assertEqual(first["sync_commit"], self.base)
        self.assertEqual(first["observed_official_head"], self.head)
        self.advance("risk/data", "next", parent=self.head)
        second = self.verify(first)
        self.assertEqual(second["identity"], first["identity"])
        self.assertEqual(second["official_forward_count"], 2)

    def follow_fork(self, head):
        self.git(self.fork, "fetch", "--no-tags", str(self.official), head)
        self.git(self.fork, "update-ref", "refs/heads/dev", head)

    def test_manager_only_fork_advance_preserves_sync_identity_and_legacy_replay(self):
        legacy = self.verify()
        legacy["schema_version"] = 2
        legacy.pop("observed_fork_dev_head", None)
        self.head = self.advance("manager/next", "second", parent=self.head)
        self.follow_fork(self.head)
        proof = self.verify(legacy)
        self.assertEqual(proof["schema_version"], 3)
        self.assertEqual(proof["observed_fork_dev_head"], self.head)
        self.assertEqual(proof["sync_commit"], self.base)
        self.assertEqual(proof["identity"], self.expected)
        self.assertEqual(proof["official_forward_count"], 2)
        self.assertEqual(self.verify(proof), proof)
        with self.assertRaisesRegex(k.FreshnessError, "identity changed"):
            k.verify_remote(self.integration, self.base, k.identity(self.official, self.head),
                            official_url=str(self.official), fork_url=str(self.fork))
        for field in ("observed_fork_dev_head", "sync_commit"):
            altered = copy.deepcopy(proof)
            altered[field] = self.integration
            with self.assertRaises(k.FreshnessError):
                self.verify(altered)
        malformed = copy.deepcopy(legacy)
        malformed["observed_fork_dev_head"] = self.base
        with self.assertRaises(k.FreshnessError):
            self.verify(malformed)
        for value in (None, 123, "not-a-commit"):
            malformed = {**proof, "observed_fork_dev_head": value}
            with self.assertRaises(k.FreshnessError):
                self.verify(malformed)
        malformed = dict(proof)
        del malformed["observed_fork_dev_head"]
        with self.assertRaises(k.FreshnessError):
            self.verify(malformed)

    def test_fork_consumed_changes_and_rewrite_reject(self):
        for path in ("kernel/sub/input.c", "shared/detail.h"):
            changed = self.commit({**self.files, path: ("100644", "changed")}, self.base, repo=self.fork)
            self.git(self.fork, "update-ref", "refs/heads/dev", changed)
            with self.assertRaisesRegex(k.FreshnessError, "consumed"):
                self.verify()
        self.follow_fork(self.head)
        proof = self.verify()
        rewritten = self.commit({**self.files, "manager/rewrite": ("100644", "sibling")}, self.base, repo=self.fork)
        self.git(self.fork, "update-ref", "refs/heads/dev", rewritten)
        with self.assertRaisesRegex(k.FreshnessError, "rewrote"):
            self.verify(proof)

    def test_ambiguous_fork_or_official_merge_base_rejects(self):
        original = k.git
        for side in ("fork", "official"):
            def ambiguous(repo, *args):
                if (args[:3] == ("merge-base", "--all", self.integration)
                        and args[-1] == (self.base if side == "fork" else self.head)):
                    return self.base + "\n" + self.head
                return original(repo, *args)
            with self.subTest(side=side), mock.patch.object(k, "git", side_effect=ambiguous):
                with self.assertRaisesRegex(k.FreshnessError, "synchronization point changed"):
                    self.verify()

    def test_fork_ref_race_during_proof_rejects(self):
        original = k.prove
        def moving(*args):
            result = original(*args)
            self.follow_fork(self.head)
            return result
        with mock.patch.object(k, "prove", side_effect=moving):
            with self.assertRaisesRegex(k.FreshnessError, "refs or tags moved during"):
                self.verify()

    def test_full_kernel_blob_mode_setup_kbuild_and_symlink_changes_reject(self):
        for path, mode in [("kernel/sub/input.c", "100644"), ("kernel/setup.sh", "100755"),
                           ("kernel/Kbuild", "100644"), ("kernel/sub/input.c", "100755"),
                           ("kernel/sub/input.c", "120000")]:
            with self.subTest(path=path, mode=mode):
                self.advance(path, "input" if mode == "100755" else "changed", mode)
                with self.assertRaisesRegex(k.FreshnessError, "consumed"):
                    self.verify()

    def test_uapi_only_advance_rejects_stale_recorded_pair(self):
        first = self.verify()
        self.files["userspace/x"] = ("100644", "new")
        head = self.advance("uapi/feature.h", "new header", parent=self.head)
        self.assertEqual(k.git(self.official, "diff-tree", "--no-commit-id", "--name-only", "-r", self.head, head),
                         "uapi/feature.h")
        self.assertEqual(k.git(self.official, "rev-parse", f"{self.base}:kernel"),
                         k.git(self.official, "rev-parse", f"{head}:kernel"))
        with self.assertRaisesRegex(k.FreshnessError, "consumed kernel inputs changed"):
            self.verify(first)

    def test_transitive_target_blob_mode_tree_and_link_changes_reject(self):
        for path, mode, content in (("shared/detail.h", "100644", "new"),
                                    ("shared/detail.h", "100755", "detail"),
                                    ("uapi/new.h", "100644", "new"),
                                    ("uapi/detail.h", "120000", "feature.h")):
            with self.subTest(path=path, mode=mode):
                self.advance(path, content, mode)
                with self.assertRaisesRegex(k.FreshnessError, "consumed kernel inputs changed"):
                    self.verify()

    def test_unsafe_dangling_and_cyclic_links_fail_closed(self):
        for target in ("/etc/passwd", "../../../etc/passwd", "../../missing",
                       "../../.git/config", "uapi", "..", "../../uapi/detail.h/child", ""):
            with self.subTest(target=target):
                commit = self.commit({**self.files, "kernel/include/uapi": ("120000", target)})
                with self.assertRaises(k.FreshnessError):
                    k.kernel(self.official, commit)
        for extra in ({"uapi/detail.h": ("120000", "../kernel/include/uapi")},
                      {"uapi/detail.h": ("120000", "other"), "uapi/other": ("120000", "detail.h")}):
            with self.subTest(extra=extra):
                with self.assertRaises(k.FreshnessError):
                    k.kernel(self.official, self.commit({**self.files, **extra}))

    def test_intermediate_links_and_parent_components_follow_git_targets(self):
        files = {**self.files, "kernel/indirect.h": ("120000", "../alias/../detail.h"),
                 "alias": ("120000", "shared/nested"), "shared/nested/keep": ("100644", "keep"),
                 "detail.h": ("100644", "wrong lexical target")}
        commit = self.commit(files)
        inventory = k.kernel(self.official, commit)
        self.assertTrue(inventory["resolved_links"]["kernel/indirect.h"].endswith("\tshared/detail.h"))
        self.assertIn("alias", inventory["resolved_links"])
        changed = self.commit({**files, "shared/detail.h": ("100644", "changed")}, commit)
        self.assertNotEqual(inventory, k.kernel(self.official, changed))
        unrelated = self.commit({**files, "detail.h": ("100644", "irrelevant")}, commit)
        self.assertEqual(inventory, k.kernel(self.official, unrelated))

    def test_link_resolution_has_a_finite_bound(self):
        files = {**self.files, "kernel/chain": ("120000", "../chain/0")}
        files.update({f"chain/{i}": ("120000", str(i + 1)) for i in range(50)})
        files["chain/50"] = ("100644", "end")
        with self.assertRaises(k.FreshnessError):
            k.kernel(self.official, self.commit(files))

    def test_link_targets_cannot_be_missing_objects_or_gitlinks(self):
        kernel = k.git(self.official, "rev-parse", f"{self.base}:kernel")
        for mode, kind, oid in (("100644", "blob", "a" * 40),
                                ("160000", "commit", self.base)):
            with self.subTest(mode=mode):
                tree = self.git(self.official, "mktree", "--missing", data=(
                    f"040000 tree {kernel}\tkernel\n{mode} {kind} {oid}\tuapi\n").encode())
                commit = self.git(self.official, "commit-tree", tree, data=b"unresolvable input\n")
                with self.assertRaises(k.FreshnessError):
                    k.kernel(self.official, commit)

    def test_resolved_targets_bound_in_recorded_and_phase_evidence(self):
        first = self.verify()
        for field in ("consumed_official_kernel", "consumed_integration_kernel"):
            for change in ("omit", "target", "mode", "blob"):
                altered = copy.deepcopy(first)
                links = altered[field]["resolved_links"]
                if change == "omit":
                    links.clear()
                elif change == "target":
                    links["kernel/include/uapi"] = links["kernel/include/uapi"].replace("\tuapi", "\tuserspace")
                elif change == "mode":
                    links["uapi/detail.h"] = links["uapi/detail.h"].replace("100644", "100755")
                else:
                    links["kernel/include/uapi"] = "040000 tree " + "a" * 40 + "\tuapi"
                with self.subTest(field=field, change=change):
                    with self.assertRaisesRegex(k.FreshnessError, "tampered"):
                        self.verify(altered)
                    with self.assertRaises(k.FreshnessError):
                        k.validate_phases({"pre_build": first, "post_compile": altered, "pre_package": first},
                                          self.integration, self.base, self.expected, first)

    def test_rewrite_below_sync_rejects_even_same_kernel(self):
        rewritten = self.commit({**self.files, "risk/rewrite": ("100644", "rewrite")})
        self.git(self.official, "update-ref", "refs/heads/dev", rewritten)
        with self.assertRaises(k.FreshnessError):
            self.verify()

    def test_rewrite_after_recorded_head_rejects(self):
        first = self.verify()
        self.advance("risk/rewrite", "sibling")
        with self.assertRaisesRegex(k.FreshnessError, "rewrote"):
            self.verify(first)

    def test_tampered_inventory_and_forward_count_reject(self):
        first = self.verify()
        for field in ("inventory", "count"):
            altered = copy.deepcopy(first)
            if field == "inventory":
                altered["consumed_official_kernel"]["entries_sha256"] = "a" * 64
            else:
                altered["official_forward_count"] = 42
            with self.assertRaisesRegex(k.FreshnessError, "tampered"):
                self.verify(altered)

    def test_new_nearer_tag_on_sync_rejects(self):
        for repo in (self.official, self.fork):
            self.git(repo, "tag", "-a", "v9.0.0", self.base, "-m", "new identity")
        with self.assertRaisesRegex(k.FreshnessError, "identity changed"):
            self.verify()

    def test_changed_tag_object_rejects(self):
        self.git(self.official, "tag", "-fa", "v1.0.0", self.base, "-m", "retag")
        with self.assertRaisesRegex(k.FreshnessError, "tag-derived identity differs"):
            self.verify()

    def test_latest_fork_pair_and_origin_default_are_required(self):
        self.git(self.fork, "update-ref", "refs/heads/dev-susfs", self.base)
        with self.assertRaisesRegex(k.FreshnessError, "pair changed"):
            self.verify()
        self.git(self.fork, "update-ref", "refs/heads/dev-susfs", self.integration)
        self.git(self.fork, "symbolic-ref", "HEAD", "refs/heads/dev-susfs")
        with self.assertRaises(k.FreshnessError):
            self.verify()

    def test_transport_malformed_duplicate_and_missing_refs_reject(self):
        for response in (b"", b"bad\trefs/heads/dev\n", (self.base + "\trefs/heads/dev\n").encode() * 2,
                         b"\xff", (self.base + "\trefs/heads/other\n").encode()):
            with self.subTest(response=response), mock.patch.object(k, "run", return_value=response):
                with self.assertRaises(k.FreshnessError):
                    k.snapshot(str(self.official), False)
        with self.assertRaises(k.FreshnessError):
            k.snapshot(str(self.root / "absent.git"), False)

    def test_fetch_must_match_exact_remote_snapshot(self):
        observed = k.snapshot(str(self.official), False)
        self.advance("risk/race", "moved", parent=self.head)
        with self.assertRaisesRegex(k.FreshnessError, "remote/fetch binding"):
            k.fetch(self.root / "race.git", str(self.official), observed, False)

    def test_tag_moves_during_proof_reject(self):
        real_prove = k.prove
        def moving(*args):
            result = real_prove(*args)
            self.git(self.official, "update-ref", "refs/tags/v2.0.0", self.head)
            return result
        with mock.patch.object(k, "prove", side_effect=moving):
            with self.assertRaisesRegex(k.FreshnessError, "refs or tags moved during"):
                self.verify()

    def test_consumed_advance_accepts_only_after_latest_pair_is_ready(self):
        head = self.advance("kernel/sub/input.c", "new kernel")
        with self.assertRaises(k.FreshnessError):
            self.verify()
        self.git(self.fork, "fetch", "--no-tags", str(self.official), head)
        self.base = head
        self.files["kernel/sub/input.c"] = ("100644", "new kernel")
        self.integration = self.commit({**self.files, "kernel/integration.c": ("100644", "integration")}, head, repo=self.fork)
        self.git(self.fork, "update-ref", "refs/heads/dev", head)
        self.git(self.fork, "update-ref", "refs/heads/dev-susfs", self.integration)
        self.expected = k.identity(self.official, head)
        self.assertEqual(self.verify()["sync_commit"], head)

    def test_both_family_three_phase_cli_reproves_and_attests_true_heads(self):
        original = k.verify_remote
        def local(*args, **kwargs):
            return original(*args, **kwargs, official_url=str(self.official), fork_url=str(self.fork))
        for family in ("android12", "android15"):
            with self.subTest(family=family):
                workspace = self.root / family
                (workspace / "reproducibility").mkdir(parents=True)
                (workspace / ".github/config").mkdir(parents=True)
                self.follow_fork(self.head)
                proof = self.verify()
                name = "latest-component-refresh.json" if family == "android12" else "android15-6.6-component-refresh.json"
                (workspace / "reproducibility" / name).write_text(json.dumps({k.FIELD: proof}))
                values = {"KERNELSU_COMMIT": self.integration, "KERNELSU_BASE_COMMIT": self.base,
                          "EXPECTED_KERNELSU_VERSION": self.expected["version"], "KERNELSU_TAG": self.expected["tag"],
                          "KERNELSU_TAG_OBJECT": self.expected["tag_object"], "KERNELSU_TAG_COMMIT": self.expected["tag_commit"]}
                (workspace / "build-gki-5.10.sh").write_text("".join(f'readonly {key}="{value}"\n' for key, value in values.items()))
                (workspace / ".github/config/android15-6.6.json").write_text(json.dumps({
                    "dependencies": {"kernelsu_next": self.integration, "kernelsu_base": self.base},
                    "kernelsu_identity": self.expected}))
                output = workspace / "phases.json"
                for index, phase in enumerate(("pre_build", "post_compile", "pre_package")):
                    if index:
                        self.head = self.advance("risk/" + family + phase, phase, parent=self.head)
                    self.follow_fork(self.head)
                    argv = ["proof", "--workspace", str(workspace), "--family", family, "--phase", phase, "--output", str(output)]
                    with mock.patch.object(k, "verify_remote", side_effect=local) as verify, mock.patch.object(sys, "argv", argv):
                        k.main()
                    self.assertEqual(verify.call_count, 1)
                    self.assertEqual(json.loads(output.read_text())[phase]["observed_official_head"], self.head)
                phases = json.loads(output.read_text())
                k.validate_phases(phases, self.integration, self.base, self.expected)
                for missing in phases:
                    with self.assertRaises(k.FreshnessError):
                        k.validate_phases({key: value for key, value in phases.items() if key != missing}, self.integration, self.base, self.expected)

    def test_each_phase_rejects_consumed_change_without_success_attestation(self):
        for phase in ("pre_build", "post_compile", "pre_package"):
            self.git(self.official, "update-ref", "refs/heads/dev", self.head)
            first = self.verify()
            self.advance("kernel/Kbuild", "changed", parent=self.head)
            with self.subTest(phase=phase), self.assertRaises(k.FreshnessError):
                self.verify(first)

    def test_pershoot_only_base_is_not_official_ancestry(self):
        self.git(self.fork, "update-ref", "refs/heads/dev", self.integration)
        with self.assertRaises(k.FreshnessError):
            k.verify_remote(self.integration, self.integration,
                            official_url=str(self.official), fork_url=str(self.fork))

    def test_recorded_phase_tampering_and_missing_phase_fail_closed(self):
        first = self.verify()
        parts = {"kernelsu_next": {"new": self.integration}, "kernelsu_base": {"new": self.base}}
        plan = {"components": parts, "kernelsu": {"expected_version": self.expected["version"],
                "version_tag": self.expected["tag"], "version_tag_object": self.expected["tag_object"],
                "version_tag_commit": self.expected["tag_commit"]}, k.FIELD: first}
        phases = {phase: copy.deepcopy(first) for phase in ("pre_build", "post_compile", "pre_package")}
        original = k.verify_remote
        def local(*args, **kwargs):
            return original(*args, **kwargs, official_url=str(self.official), fork_url=str(self.fork))
        with mock.patch.object(k, "verify_remote", side_effect=local):
            k.reprove_calibration(plan, {k.FIELD: phases})
            for field in ("official_forward_count", "consumed_official_kernel"):
                altered = copy.deepcopy(phases)
                for phase in altered.values():
                    if field == "official_forward_count":
                        phase[field] = 99
                    else:
                        phase[field]["entries_sha256"] = "b" * 64
                with self.assertRaises(k.FreshnessError):
                    k.reprove_calibration(plan, {k.FIELD: altered})
            with self.assertRaises(k.FreshnessError):
                k.reprove_calibration(plan, {k.FIELD: {"pre_build": first}})
            altered_plan = copy.deepcopy(plan)
            altered_plan[k.FIELD] = None
            with self.assertRaises(k.FreshnessError):
                k.reprove_plan(altered_plan)

    def test_previous_persisted_head_rejects_rewrite_during_rediscovery(self):
        first = self.verify()
        self.advance("risk/sibling", "rewrite")
        # A fresh observation alone cannot establish whether the branch rewrote.
        self.verify()
        with self.assertRaisesRegex(k.FreshnessError, "persisted observed head"):
            k.verify_remote(self.integration, self.base, self.expected,
                            official_url=str(self.official), fork_url=str(self.fork),
                            previous_head=first["observed_official_head"])
        self.advance("risk/forward", "next", parent=self.head)
        k.verify_remote(self.integration, self.base, self.expected,
                        official_url=str(self.official), fork_url=str(self.fork),
                        previous_head=first["observed_official_head"])

    def test_previous_observation_is_bound_to_persisted_plan_approval(self):
        first = self.verify()
        plan = {"components": {"kernelsu_next": {"new": self.integration}, "kernelsu_base": {"new": self.base}},
                "kernelsu": {"expected_version": self.expected["version"], "version_tag": self.expected["tag"],
                            "version_tag_object": self.expected["tag_object"], "version_tag_commit": self.expected["tag_commit"]},
                k.FIELD: first}
        report = self.root / "refresh.json"
        approval = self.root / "refresh-approval.json"
        report.write_text(json.dumps(plan))
        approval.write_text(json.dumps({"refresh_plan_sha256": k.hashlib.sha256(report.read_bytes()).hexdigest()}))
        self.assertEqual(k.prior_official_head(report), self.head)
        plan[k.FIELD]["official_forward_count"] = 99
        report.write_text(json.dumps(plan))
        with self.assertRaisesRegex(k.FreshnessError, "approval binding"):
            k.prior_official_head(report)


def rewrite_fixture(fixture):
    """Divergent official and integration histories, with real consumed changes."""
    old_base = fixture.head
    fixture.git(fixture.fork, "fetch", "--no-tags", str(fixture.official), old_base)
    old_integration = fixture.commit({**fixture.files, "kernel/integration.c": ("100644", "old integration")},
                                     old_base, repo=fixture.fork)
    old = k.prove(fixture.fork, fixture.official, old_integration, old_base, old_base, old_base)
    new_files = {**fixture.files, "kernel/sub/input.c": ("100644", "reviewed changed kernel")}
    new_base = fixture.commit(new_files, fixture.base)
    fixture.git(fixture.official, "update-ref", "refs/heads/dev", new_base)
    fixture.git(fixture.official, "update-ref", "refs/tags/v1.1.0", new_base)
    fixture.git(fixture.fork, "fetch", "--no-tags", str(fixture.official), new_base)
    fixture.git(fixture.fork, "update-ref", "refs/tags/v1.1.0", new_base)
    fixture.git(fixture.fork, "update-ref", "refs/heads/dev", new_base)
    new_integration = fixture.commit({**new_files, "kernel/integration.c": ("100644", "new integration")},
                                     new_base, repo=fixture.fork)
    fixture.git(fixture.fork, "update-ref", "refs/heads/dev-susfs", new_integration)
    new = k.prove(fixture.fork, fixture.official, new_integration, new_base, new_base, new_base)
    authorization = {"schema_version": 1, "family": "android15-6.6", "relation": k.REWRITE_RELATION,
                     "history": {}}
    for side, proof in (("old", old), ("new", new)):
        authorization[side] = {"proof": proof,
            "tree": k.git(fixture.fork, "rev-parse", proof["integration"] + "^{tree}"),
            "base_tree": k.git(fixture.fork, "rev-parse", proof["sync_commit"] + "^{tree}")}
    for label, pin in (("integration", "integration"), ("base", "sync_commit")):
        authorization["history"][label] = {
            "merge_base": k.git(fixture.fork, "merge-base", "--all", old[pin], new[pin]),
            "ahead_commit_count": int(k.git(fixture.fork, "rev-list", "--count", old[pin] + ".." + new[pin])),
            "behind_commit_count": int(k.git(fixture.fork, "rev-list", "--count", new[pin] + ".." + old[pin]))}
    path = fixture.root / "rewrite-authorization.json"
    path.write_text(json.dumps(authorization, sort_keys=True) + "\n")
    digest = k.hashlib.sha256(path.read_bytes()).hexdigest()
    for name, value in (("REWRITE_PATH", path), ("REWRITE_SHA256", digest)):
        patch = mock.patch.object(k, name, value)
        patch.start()
        fixture.addCleanup(patch.stop)
    return authorization, {"family": "android15-6.6", "authorization_sha256": digest, "predecessor": old}


def rebase_fixture(fixture, authorization, context):
    new = authorization["new"]
    selected = fixture.git(fixture.fork, "commit-tree", new["tree"],
                           "-p", new["proof"]["sync_commit"], data=b"rebased integration\n")
    fixture.git(fixture.fork, "update-ref", "refs/heads/dev-susfs", selected)
    return {**context, "selected": k.selected_integration(fixture.fork, selected)}


class ReviewedRewriteTests(unittest.TestCase):
    git = OfficialFreshnessTests.git
    commit = OfficialFreshnessTests.commit
    advance = OfficialFreshnessTests.advance

    def setUp(self):
        OfficialFreshnessTests.setUp(self)
        self.authorization, self.context = rewrite_fixture(self)
        self.old = self.authorization["old"]["proof"]
        self.new = self.authorization["new"]["proof"]

    def verify(self, **kwargs):
        arguments = dict(official_url=str(self.official), fork_url=str(self.fork),
                         previous_head=self.old["observed_official_head"], rewrite=self.context)
        arguments.update(kwargs)
        return k.verify_remote(self.new["integration"], self.new["sync_commit"], self.new["identity"], **arguments)

    def test_exact_rewrite_reconstructs_original_schema2_and_schema3(self):
        for schema in (2, 3):
            record = k.historical_proof(self.old, schema)
            before = copy.deepcopy(record)
            context = {**self.context, "predecessor": record}
            self.assertEqual(self.verify(recorded=record, rewrite=context), self.new)
            self.assertEqual(record, before)
        self.assertNotEqual(self.old["consumed_official_kernel"], self.new["consumed_official_kernel"])
        self.assertEqual(self.verify(recorded=self.new), self.new)

    def test_identical_tree_rebase_and_ordinary_unchanged_observation(self):
        original = k.REWRITE_PATH.read_bytes()
        context = rebase_fixture(self, self.authorization, self.context)
        selected = context["selected"]["integration"]
        proof = k.verify_remote(selected, self.new["sync_commit"], self.new["identity"],
            recorded=self.old, rewrite=context, official_url=str(self.official), fork_url=str(self.fork))
        self.assertEqual(proof, {**self.new, "integration": selected, "reviewed_integration": context})
        self.assertEqual(context["selected"]["anchor_history"], {
            "merge_base": self.new["sync_commit"], "ahead_commit_count": 1, "behind_commit_count": 1})
        self.assertEqual(k.verify_remote(selected, self.new["sync_commit"], self.new["identity"],
            recorded=proof, official_url=str(self.official), fork_url=str(self.fork)), proof)
        self.assertEqual(k.REWRITE_PATH.read_bytes(), original)
        for key in ("history", "anchor_history"):
            changed = copy.deepcopy(context)
            changed["selected"][key]["ahead_commit_count"] += 1
            with self.subTest(key=key), self.assertRaises(k.FreshnessError):
                k.verify_remote(selected, self.new["sync_commit"], rewrite=changed,
                    official_url=str(self.official), fork_url=str(self.fork))
        original_commit = self.new["integration"]
        (self.fork / "objects" / original_commit[:2] / original_commit[2:]).unlink()
        with self.assertRaises(k.FreshnessError):
            k.verify_remote(selected, self.new["sync_commit"], recorded=proof,
                official_url=str(self.official), fork_url=str(self.fork))

    def test_rebase_rejects_blob_mode_symlink_and_non_kernel_tree_changes(self):
        files = {**self.files, "kernel/sub/input.c": ("100644", "reviewed changed kernel"),
                 "kernel/integration.c": ("100644", "new integration")}
        context = rebase_fixture(self, self.authorization, self.context)
        for path, value in (("kernel/integration.c", ("100644", "changed")),
                            ("kernel/integration.c", ("100755", "new integration")),
                            ("kernel/include/uapi", ("120000", "../../shared")),
                            ("userspace/x", ("100644", "unreviewed")),
                            ("extra/file", ("100644", "unreviewed"))):
            selected = self.commit({**files, path: value}, self.new["sync_commit"], repo=self.fork)
            self.git(self.fork, "update-ref", "refs/heads/dev-susfs", selected)
            with self.subTest(path=path, value=value), self.assertRaisesRegex(k.FreshnessError, "full tree"):
                k.selected_integration(self.fork, selected)
            forged = copy.deepcopy(context)
            forged["selected"]["integration"] = selected
            with self.assertRaises(k.FreshnessError):
                k.verify_remote(selected, self.new["sync_commit"], rewrite=forged,
                    official_url=str(self.official), fork_url=str(self.fork))

    def test_rebase_rejects_wrong_base_identity_family_predecessor_and_unapproved(self):
        context = rebase_fixture(self, self.authorization, self.context)
        selected = context["selected"]["integration"]
        arguments = dict(rewrite=context, official_url=str(self.official), fork_url=str(self.fork))
        for field, value in (("family", "android12"), ("predecessor", self.new)):
            with self.subTest(field=field), self.assertRaises(k.FreshnessError):
                k.verify_remote(selected, self.new["sync_commit"],
                    **{**arguments, "rewrite": {**context, field: value}})
        with self.assertRaises(k.FreshnessError):
            k.verify_remote(selected, self.old["sync_commit"], **arguments)
        for field, value in (("version", 1), ("tag", "v9.9.9"), ("tag_object", "0" * 40), ("tag_commit", "0" * 40)):
            with self.subTest(field=field), self.assertRaises(k.FreshnessError):
                k.verify_remote(selected, self.new["sync_commit"], {**self.new["identity"], field: value}, **arguments)
        with self.assertRaises(k.FreshnessError):
            k.verify_remote(selected, self.new["sync_commit"], recorded=self.old,
                **{**arguments, "rewrite": None})
        wrong_parent = self.git(self.fork, "commit-tree", self.authorization["new"]["tree"],
                                "-p", self.base, data=b"wrong base\n")
        self.git(self.fork, "update-ref", "refs/heads/dev-susfs", wrong_parent)
        with self.assertRaises(k.FreshnessError):
            k.verify_remote(wrong_parent, self.new["sync_commit"],
                **{**arguments, "rewrite": {**self.context, "selected": k.selected_integration(self.fork, wrong_parent)}})

    def test_every_authorization_field_is_hash_bound(self):
        original = k.REWRITE_PATH.read_bytes()
        def leaves(value, path=()):
            if isinstance(value, dict):
                for key, item in value.items():
                    yield from leaves(item, (*path, key))
            else:
                yield path
        for path in leaves(self.authorization):
            altered = copy.deepcopy(self.authorization)
            cursor = altered
            for key in path[:-1]:
                cursor = cursor[key]
            cursor[path[-1]] = None
            k.REWRITE_PATH.write_text(json.dumps(altered))
            with self.subTest(field=path), self.assertRaisesRegex(k.FreshnessError, "authorization hash"):
                k.validate_rewrite_context(self.context, self.new["integration"], self.new["sync_commit"])
        k.REWRITE_PATH.write_bytes(original)

    def test_predecessor_family_pair_and_schema_tampering_fail(self):
        contexts = [{**self.context, key: value} for key, value in (
            ("family", "android12"), ("authorization_sha256", "0" * 64), ("predecessor", None))]
        for field in self.old:
            contexts.append({**self.context, "predecessor": {**self.old, field: None}})
        for context in contexts:
            with self.subTest(context=context), self.assertRaises(k.FreshnessError):
                self.verify(rewrite=context)
        for integration, base in ((self.old["integration"], self.new["sync_commit"]),
                                  (self.new["integration"], self.old["sync_commit"])):
            with self.assertRaises(k.FreshnessError):
                k.validate_rewrite_context(self.context, integration, base)
        with self.assertRaises(k.FreshnessError):
            self.verify(previous_head=self.old["integration"])
        with self.assertRaises(k.FreshnessError):
            self.verify(rewrite=None)

    def test_sibling_rewrite_and_lost_old_objects_fail(self):
        sibling = self.commit({**self.files, "userspace/sibling": ("100644", "unapproved")}, self.base)
        self.git(self.official, "update-ref", "refs/heads/dev", sibling)
        with self.assertRaises(k.FreshnessError):
            self.verify()
        self.git(self.official, "update-ref", "refs/heads/dev", self.new["sync_commit"])
        old = self.old["sync_commit"]
        (self.official / "objects" / old[:2] / old[2:]).unlink()
        with self.assertRaises(k.FreshnessError):
            self.verify()

    def test_future_forward_observation_preserves_normal_ancestry_guards(self):
        future = self.commit({**self.files, "kernel/sub/input.c": ("100644", "reviewed changed kernel"),
                              "manager/next": ("100644", "future")}, self.new["sync_commit"])
        self.git(self.official, "update-ref", "refs/heads/dev", future)
        proof = self.verify(recorded=self.new)
        self.assertEqual(proof["observed_official_head"], future)
        self.assertEqual(proof["official_forward_count"], 1)
        # The same tuple needs no exception for an ordinary post-transition observation.
        self.assertEqual(self.verify(recorded=proof, rewrite=None,
                                     previous_head=self.new["sync_commit"]), proof)
        sibling = self.commit({**self.files, "manager/next": ("100644", "sibling")}, self.new["sync_commit"])
        self.git(self.official, "update-ref", "refs/heads/dev", sibling)
        with self.assertRaises(k.FreshnessError):
            self.verify(recorded=proof)

    def test_recorded_historical_consumed_proof_is_not_rebased_to_new_tuple(self):
        for field in ("identity", "consumed_official_kernel", "consumed_integration_kernel"):
            altered = {**self.old, field: self.new[field]}
            if altered == self.old:
                continue
            with self.subTest(field=field), self.assertRaises(k.FreshnessError):
                self.verify(recorded=altered)
        original = k.snapshot
        with mock.patch.object(k, "snapshot", wraps=original) as snapshot:
            calls = 0
            def moved(url, fork):
                nonlocal calls
                calls += 1
                result = original(url, fork)
                if calls == 3:
                    result["refs"]["refs/tags/v99.0.0"] = self.new["sync_commit"]
                return result
            snapshot.side_effect = moved
            with self.assertRaisesRegex(k.FreshnessError, "moved during"):
                self.verify()


if __name__ == "__main__":
    unittest.main()
