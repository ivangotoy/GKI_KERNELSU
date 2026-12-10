#!/usr/bin/env python3
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import hmac
import importlib.util
import inspect
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
import uuid
import xml.etree.ElementTree as ET
from unittest import mock
from tests.nomount_fixture import nomount_observation

try:
    from tests import _disk_scratch
except ModuleNotFoundError:
    import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]

TOOL = ROOT / "tools/refresh_android12_components.py"
WORKFLOW = ROOT / ".forgejo/workflows/refresh-android12-components.yml"
BUILD_WORKFLOW = ROOT / ".forgejo/workflows/build-gki.yml"
BUILD_SCRIPT = ROOT / "build-gki-5.10.sh"
WILD_UPSTREAM_TEST = ROOT / "tests/test_wild_upstream_contract.py"
RUN_583_PLAN_FIXTURE = (
    ROOT / "tests/fixtures/android12-run583-authentic-refresh-plan.json"
)
RUN_701_PLAN_FIXTURE = ROOT / 'tests/fixtures/android12-run701-refresh-plan.json'
RUN_701_PLAN_SHA256 = '0feade17d8556123eb71ba9cdb1eedfc19c0918e05578315d4c58829744d07a9'


def run701_plan():
    raw = RUN_701_PLAN_FIXTURE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != RUN_701_PLAN_SHA256:
        raise AssertionError('public run701 fixture adaptation bytes changed')
    return json.loads(raw)

AUDITED_KERNELSU_OLD = "daf1347b3ca1b8bd78d37a9024e6e7de6863534c"
AUDITED_KERNELSU_NEW = "1ce76ef55805697fcfa56aa18fb8dacd06b0dafb"
AUDITED_KERNELSU_TREE_RECORDS = {
    f"{AUDITED_KERNELSU_NEW}:kernel/setup.sh":
        "100755 blob 94b94d9546f21cadca3bc87ab96b1bc97330911e\tkernel/setup.sh",
    f"{AUDITED_KERNELSU_NEW}:kernel/Kbuild":
        "100644 blob f51f739a6162572d4ab71a8eae22855fb5250c21\tkernel/Kbuild",
    f"{AUDITED_KERNELSU_NEW}:kernel/Kconfig":
        "100644 blob 1f30a997c9756a80b9946a9be74cefe4d5d9c1d5\tkernel/Kconfig",
    f"{AUDITED_KERNELSU_OLD}:kernel/manager/apk_sign.c":
        "100644 blob 63d3edd9d8e766afd4fc9b1dc044ed16eeaf99f6\tkernel/manager/apk_sign.c",
    f"{AUDITED_KERNELSU_NEW}:kernel/manager/apk_sign.c":
        "100644 blob e40aa9eea69c4675d81ff64919da87f2ee4110b2\tkernel/manager/apk_sign.c",
    f"{AUDITED_KERNELSU_NEW}:userspace/ksud/src/lkm_image.rs":
        "100644 blob 40d0a2dacf44d70622e964e3d314dd6c9b4d3f9a\tuserspace/ksud/src/lkm_image.rs",
    f"{AUDITED_KERNELSU_NEW}:userspace/ksud/src/lkm_image_bootstrap.S":
        "100644 blob 0ae6eba0d4437bc201566303e8769cff0e038bc0\tuserspace/ksud/src/lkm_image_bootstrap.S",
    f"{AUDITED_KERNELSU_NEW}:userspace/ksud/src/lkm_image_btf.rs":
        "100644 blob 1645568d5a7ff56788adfa71f7df81b190982cd5\tuserspace/ksud/src/lkm_image_btf.rs",
}


def audited_kernelsu_fixture_rev_parse(repository, *args):
    del repository
    if len(args) != 2 or args[0] != "rev-parse":
        raise AssertionError(f"unexpected fixture query: {args}")
    spec = args[1]
    record = AUDITED_KERNELSU_TREE_RECORDS[spec]
    mode, kind, oid_path = record.split(maxsplit=2)
    oid, path = oid_path.split("\t", 1)
    if mode not in {"100644", "100755"} or kind != "blob":
        raise AssertionError(f"malformed audited tree record: {record}")
    if path != spec.split(":", 1)[1]:
        raise AssertionError(f"audited tree record path mismatch: {record}")
    return oid


def load_tool():
    from tools import refresh_android12_components
    return refresh_android12_components


def expected_refresh_plan_sha256(tool, environment=os.environ):
    if "GKI_REFRESH_PLAN_SHA256" not in environment:
        return tool.RUN_562_PLAN_SHA256
    expected_sha256 = environment["GKI_REFRESH_PLAN_SHA256"]
    if tool.HEX64.fullmatch(expected_sha256) is None:
        raise AssertionError(
            "GKI_REFRESH_PLAN_SHA256 must be exactly 64 lowercase hex characters"
        )
    return expected_sha256


def validated_candidate_plan_binding(tool, environment=os.environ):
    plan_file = environment.get("GKI_REFRESH_PLAN_FILE")
    plan_sha256 = environment.get("GKI_REFRESH_PLAN_SHA256")
    if plan_file is None and plan_sha256 is None:
        return False
    if plan_file is None or plan_sha256 is None:
        raise AssertionError(
            "candidate evidence requires both GKI_REFRESH_PLAN_FILE and "
            "GKI_REFRESH_PLAN_SHA256"
        )
    expected_sha256 = expected_refresh_plan_sha256(tool, environment)
    plan_path = pathlib.Path(plan_file)
    if (
        not plan_path.is_absolute()
        or plan_path.is_symlink()
        or not plan_path.is_file()
    ):
        raise AssertionError(
            "GKI_REFRESH_PLAN_FILE must be an absolute non-symlink file"
        )
    actual_sha256 = hashlib.sha256(plan_path.read_bytes()).hexdigest()
    if actual_sha256 != expected_sha256:
        raise AssertionError(
            "GKI_REFRESH_PLAN_FILE does not match GKI_REFRESH_PLAN_SHA256"
        )
    reviewed = json.loads(plan_path.read_bytes())
    if reviewed.get("selected_source", {}).get("branch_ref") == "refs/heads/android15-6.6-lts":
        # Full shared-consumer validation also runs under Android15 candidates.
        # Validate that binding before selecting Android12 steady-state evidence.
        other_plan = ROOT / "reproducibility/android15-6.6-component-refresh.json"
        if other_plan.read_bytes() != plan_path.read_bytes():
            raise AssertionError("Android15 candidate plan is not committed exactly")
        from tools import refresh_android15_6_6_components as android15
        android15.validate_plan(reviewed, json.loads((ROOT / ".github/config/android15-6.6.json").read_text()), applied=True)
        return False
    return True


def disk_test_work(test_case, label):
    configured_root = os.environ.get("GKI_TEST_DISK_ROOT")
    disk_root = (
        pathlib.Path(configured_root)
        if configured_root
        else pathlib.Path.home() / ".cache" / "gki-refresh-unit-tests"
    )
    if not disk_root.is_absolute():
        raise AssertionError("GKI_TEST_DISK_ROOT must be absolute")
    disk_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    work = disk_root / f"{label}-{uuid.uuid4().hex}"
    work.mkdir(mode=0o700)
    test_case.addCleanup(shutil.rmtree, work, ignore_errors=True)
    return work


def copied_refresh_evidence_state(test_case, tool, label, sources=None):
    work = disk_test_work(test_case, label)
    defaults = tool.defaults(ROOT)
    names = ("build", "validator", "report", "approval")
    sources = sources or defaults
    paths = {}
    for name in names:
        source = sources.get(name, defaults[name])
        destination = work / defaults[name].relative_to(ROOT)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        paths[name] = destination
    wild_upstream = work / WILD_UPSTREAM_TEST.relative_to(ROOT)
    wild_upstream.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(
        sources.get("wild_upstream_test", WILD_UPSTREAM_TEST), wild_upstream
    )
    paths["wild_upstream_test"] = wild_upstream
    return paths


def committed_refresh_evidence_sources(test_case, tool, commit):
    work = disk_test_work(test_case, "committed-refresh-sources")
    defaults = tool.defaults(ROOT)
    sources = {}
    for name in (
        "build",
        "validator",
        "report",
        "approval",
        "wild_upstream_test",
    ):
        source = WILD_UPSTREAM_TEST if name == "wild_upstream_test" else defaults[name]
        relative = source.relative_to(ROOT)
        result = subprocess.run(
            ["git", "-C", str(ROOT), "show", f"{commit}:{relative}"],
            check=True,
            capture_output=True,
        )
        destination = work / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(result.stdout)
        if name == "build":
            # Present historical build inputs under the current output naming
            # contract; immutable plan and calibration bytes stay untouched.
            build_text = destination.read_text()
            old_name = tool.one_assignment(build_text, "OUTPUT_NAME")
            version = tool.one_assignment(build_text, "SELECTED_KERNEL_VERSION")
            destination.write_text(build_text.replace(old_name, f"gki-a12-{version}.zip"))
        sources[name] = destination
    return sources


def active_refresh_evidence_sources(test_case, tool, environment=os.environ):
    defaults = tool.defaults(ROOT)
    if validated_candidate_plan_binding(tool, environment) and not tool.calibration_is_pending(
        defaults["build"].read_text()
    ):
        return defaults, environment
    return committed_refresh_evidence_sources(test_case, tool, "HEAD"), {}




def run_refresh_source_evidence_validator(
    validator_path,
    build_path,
    plan_path,
    approval_path,
    *,
    environment,
    nomount_contract_path=None,
    refresh_baseline_only=False,
):
    validator = validator_path.read_text()
    function = validator.split("validate_refresh_source_evidence() {", 1)[1]
    python_source = function.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    if nomount_contract_path is not None:
        loader = "from tools import refresh_android12_components as tool"
        assert python_source.count(loader) == 1
        python_source = python_source.replace(
            loader, loader + f"\ntool.NOMOUNT_CONTRACT = pathlib.Path({str(nomount_contract_path)!r})"
        )
    process_environment = os.environ.copy()
    process_environment.pop("GKI_REFRESH_PLAN_FILE", None)
    process_environment.pop("GKI_REFRESH_PLAN_SHA256", None)
    process_environment.update(environment)
    # Consuming-step tests can deliberately unset these variables. Keep their
    # parent environment intact while giving the child verified disk scratch.
    scratch = _disk_scratch.directory(process_environment.get('TMPDIR', str(_disk_scratch.ROOT)))
    cache = _disk_scratch.directory(process_environment.get('PYTHONPYCACHEPREFIX', str(scratch / 'pycache')))
    process_environment.update(TMPDIR=str(scratch), PYTHONPYCACHEPREFIX=str(cache))
    return subprocess.run(
        [
            "python3",
            "-",
            str(ROOT / ".github/config/android12-5.10.json"),
            str(plan_path),
            str(approval_path),
            str(build_path),
            str(TOOL),
            str(validator_path),
            "true" if refresh_baseline_only else "false",
        ],
        input=python_source,
        text=True,
        capture_output=True,
        env=process_environment,
        check=False,
    )


class RefreshPlanSha256ContractTests(unittest.TestCase):
    RUN_583_PLAN_SHA256 = (
        "cf389acc319cd369693516ed6b6782fb9a7679b8d0307d95f42707b297366b4d"
    )

    def test_consuming_validator_with_unset_scratch_environment(self):
        environment = dict(os.environ)
        for key in ('PYTHONPATH', 'TMPDIR', 'TMP', 'TEMP', 'PYTHONPYCACHEPREFIX', 'GKI_TEST_DISK_ROOT', 'GKI_TEST_TMPDIR'):
            environment.pop(key, None)
        # Exercise the real disk fallback under the controller-owned root.
        source = "from unittest import mock; from pathlib import Path; import os; " + \
            "p=mock.patch.object(Path, 'home', return_value=Path(" + repr(str(_disk_scratch.ROOT)) + ")); p.start(); " + \
            "from tests import _disk_scratch; print(_disk_scratch.ROOT)"
        result = subprocess.run(['python3', '-c', source], cwd=ROOT, env=environment, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("TMPDIR", result.stderr)

    def test_committed_baseline_uses_historical_plan_sha256(self):
        tool = load_tool()

        self.assertEqual(
            expected_refresh_plan_sha256(tool, {}),
            tool.RUN_562_PLAN_SHA256,
        )

    def test_bound_candidate_uses_exact_plan_sha256(self):
        tool = load_tool()
        candidate_sha256 = (
            "febd2927e781cf8c616e32ecffb6501534ab3f1ec7e0f023412b61924dd605cc"
        )

        self.assertEqual(
            expected_refresh_plan_sha256(
                tool,
                {"GKI_REFRESH_PLAN_SHA256": candidate_sha256},
            ),
            candidate_sha256,
        )

    def test_malformed_bound_candidate_plan_sha256_is_rejected(self):
        tool = load_tool()

        for malformed in ("", "abc", "F" * 64, "g" * 64, "0" * 63, "0" * 65):
            with self.subTest(malformed=malformed):
                with self.assertRaisesRegex(
                    AssertionError,
                    "GKI_REFRESH_PLAN_SHA256 must be exactly 64 lowercase hex characters",
                ):
                    expected_refresh_plan_sha256(
                        tool,
                        {"GKI_REFRESH_PLAN_SHA256": malformed},
                    )

    def test_active_evidence_uses_frozen_candidate_worktree_only_after_freeze(self):
        tool = load_tool()
        defaults = tool.defaults(ROOT)
        plan_path = defaults["report"]
        environment = {
            "GKI_REFRESH_PLAN_FILE": str(plan_path),
            "GKI_REFRESH_PLAN_SHA256": hashlib.sha256(
                plan_path.read_bytes()
            ).hexdigest(),
        }
        committed = {"build": pathlib.Path("committed-build")}

        with mock.patch.object(
            tool, "calibration_is_pending", return_value=False
        ), mock.patch(
            f"{__name__}.committed_refresh_evidence_sources",
            return_value=committed,
        ) as committed_mock:
            sources, selected_environment = active_refresh_evidence_sources(
                self, tool, environment
            )
        self.assertEqual(sources, defaults)
        self.assertIs(selected_environment, environment)
        committed_mock.assert_not_called()

        with mock.patch.object(
            tool, "calibration_is_pending", return_value=True
        ), mock.patch(
            f"{__name__}.committed_refresh_evidence_sources",
            return_value=committed,
        ) as committed_mock:
            sources, selected_environment = active_refresh_evidence_sources(
                self, tool, environment
            )
        self.assertEqual(sources, committed)
        self.assertEqual(selected_environment, {})
        committed_mock.assert_called_once_with(self, tool, "HEAD")

    def test_complete_promoted_live_evidence_passes_without_candidate_environment(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        plan = f.apply()
        result = f.calibration(plan)
        f.freeze(result)
        text = f.build.read_text()
        approval = json.loads(f.approval.read_text())
        tool.validate_refresh_approval_evidence(approval, plan, plan_path=f.plan_path, build_text=text, pending_approval=tool.pending_refresh_approval(plan))
        tool.validate_calibration_binding(approval, text, tool.calibration_bindings(f.validator.read_text()))

    pass

    pass

    pass

    pass


def assert_refresh_evidence_contract(
    test_case,
    tool,
    build_path,
    plan_path,
    approval_path,
    *,
    environment=os.environ,
):
    build = build_path.read_text()
    plan_bytes = plan_path.read_bytes()
    plan = json.loads(plan_bytes)
    approval_bytes = approval_path.read_bytes()
    approval = json.loads(approval_bytes)
    expected_plan_sha256 = expected_refresh_plan_sha256(tool, environment)
    candidate_mode = validated_candidate_plan_binding(tool, environment)
    plan_sha256 = hashlib.sha256(plan_bytes).hexdigest()
    pending = tool.pending_refresh_approval(plan)
    historical_pending = (
        approval == pending
        and tool.calibration_is_stale(build)
        and tool.pending_calibration_matches_plan(build, plan)
    )
    source = tool.selected_source_identity(build)

    test_case.assertEqual(plan["selected_source"], source)
    test_case.assertEqual(approval["selected_source"], source)
    test_case.assertEqual(approval["resolved_manifest"], plan["resolved_manifest"])
    test_case.assertEqual(source["kmi_generation"], 9)
    test_case.assertEqual(tool.one_assignment(build, "KMI_GENERATION"), "9")
    test_case.assertEqual(
        tool.one_assignment(build, "TOOLCHAIN_NAME"),
        "zyc-clang-17.0.0-20230725",
    )
    if candidate_mode:
        test_case.assertEqual(plan_sha256, expected_plan_sha256)
        test_case.assertEqual(
            plan["policy"]["toolchain"], tool.CURRENT_TOOLCHAIN_POLICY
        )
        calibration_pending = tool.calibration_is_pending(build, nomount_pair=tool.plan_nomount_identity(plan))
        if approval == pending:
            test_case.assertTrue(calibration_pending or historical_pending)
        else:
            test_case.assertFalse(calibration_pending)
    else:
        approval_sha256 = hashlib.sha256(approval_bytes).hexdigest()
        calibration_source = tool.one_assignment(
            build, "CONFIG_HASH_CALIBRATION_SOURCE"
        )
        historical_markers = (
            plan_sha256 == tool.RUN_562_PLAN_SHA256,
            approval_sha256 == tool.RUN_562_APPROVAL_SHA256,
            calibration_source == tool.RUN_562_CLEAN_CCACHE_CALIBRATION_SOURCE,
            plan["policy"]["toolchain"]
            == tool.RUN_562_HISTORICAL_TOOLCHAIN_POLICY,
        )
        if all(historical_markers):
            test_case.assertEqual(approval["forgejo_run_id"], 562)
        elif any(historical_markers):
            test_case.fail("Android 12 refresh evidence mixes historical and live state")
        elif historical_pending:
            test_case.assertEqual(plan["policy"]["toolchain"], tool.CURRENT_TOOLCHAIN_POLICY)
        else:
            test_case.assertEqual(
                plan_sha256, approval["refresh_plan_sha256"]
            )
            test_case.assertNotEqual(approval, pending)
            test_case.assertFalse(tool.calibration_is_pending(build))
            test_case.assertEqual(
                plan["policy"]["toolchain"], tool.CURRENT_TOOLCHAIN_POLICY
            )
            validator_path = build_path.parent / "tests/validate-host-build.sh"
            if not validator_path.is_file():
                validator_path = build_path.parent / "validate-host-build.sh"
            frozen_calibrations_by_evidence_sha256 = tool.calibration_bindings(
                validator_path.read_text()
            )
            try:
                tool.validate_calibration_binding(approval, build, frozen_calibrations_by_evidence_sha256)
            except tool.RefreshError as error:
                test_case.fail(str(error))

    test_case.assertNotEqual(
        source["selected_head_commit"],
        source["patchlevel_baseline"]["peeled_commit"],
    )
    tool.validate_plan(plan, build, expected_component_pins="new")
    tool.validate_refresh_approval_evidence(
        approval,
        plan,
        plan_path=plan_path,
        build_text=build,
        pending_approval=pending,
    )


def source_transition_plan(tool, build_text, transition, *, modern=False):
    from tests.refresh_lifecycle_fixture import plan as lifecycle_plan
    result = lifecycle_plan('a12', build=build_text)
    if transition:
        candidate = tool.retarget_build_contract(build_text, transition)
        result.update(source_transition=transition, selected_source=tool.selected_source_identity(candidate),
                      resolved_manifest=tool.resolved_manifest_identity(candidate),
                      calibration_required=True, changes_detected=True)
        result['policy']['selected_source'] = 'pinned-live-lts-head-bounded-forward-retarget'
    tool.validate_plan(result, build_text)
    return result


def synthetic_forward_version(tool, build_text):
    old_sublevel = int(tool.one_assignment(build_text, "SUBLEVEL"))
    new_sublevel = old_sublevel + 2
    return new_sublevel, f"5.10.{new_sublevel}"


class _MemoryPath:
    def __init__(self, text):
        self.text = text

    def read_bytes(self):
        return self.read_text().encode()

    def read_text(self):
        return self.text

    def is_symlink(self):
        return False

    def is_file(self):
        return True


class RefreshAndroid12OwnedFixtureRegression(unittest.TestCase):
    pass

    def test_apply_plan_atomically_updates_owned_component_pin_fixture(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        plan = f.apply()
        self.assertEqual(tool.one_assignment(f.build.read_text(), 'ANYKERNEL_COMMIT'), f.component)
        self.assertEqual(plan['components']['KERNELSU_COMMIT'], plan['root_selection']['component'])
        self.assertEqual(tool.one_assignment(f.build.read_text(), 'KERNELSU_COMMIT'), tool.one_assignment(f.text, 'KERNELSU_COMMIT'))

    pass

    pass


class RefreshAndroid12ComponentsContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        configured_root = os.environ.get("GKI_TEST_DISK_ROOT")
        disk_test_root = (
            pathlib.Path(configured_root)
            if configured_root
            else pathlib.Path.home() / ".cache" / "gki-refresh-unit-tests"
        )
        if not disk_test_root.is_absolute():
            raise AssertionError("GKI_TEST_DISK_ROOT must be absolute")
        disk_test_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        cls.scratch_root = disk_test_root / "android12"
        cls.scratch_root.mkdir(mode=0o700, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        if cls.scratch_root.exists():
            shutil.rmtree(cls.scratch_root)

    def setUp(self):
        super().setUp()
        self.work = self.scratch_root / uuid.uuid4().hex
        self.work.mkdir(mode=0o700)

    def tearDown(self):
        if self.work.exists():
            shutil.rmtree(self.work)

    def test_reviews_bounded_forward_source_head_and_retargets_only_kernel_common(self):
        tool = load_tool()
        build = BUILD_SCRIPT.read_text()
        old_head = tool.one_assignment(build, "SELECTED_HEAD_COMMIT")
        new_head = "d" * 40
        new_sublevel, new_version = synthetic_forward_version(tool, build)
        manifest = (
            ROOT / tool.resolved_manifest_identity(build)["path"]
        ).read_bytes()

        def audited_git(_repository, *args):
            answers = {
                ("merge-base", old_head, new_head): old_head,
                ("rev-list", "--count", f"{old_head}..{new_head}"): "658",
                ("rev-list", "--count", f"{new_head}..{old_head}"): "0",
                ("show", f"{new_head}:Makefile"): (
                    f"VERSION = 5\nPATCHLEVEL = 10\nSUBLEVEL = {new_sublevel}\n"
                    "EXTRAVERSION =\nNAME = Dare mighty things\n"
                ),
                ("show", "-s", "--format=%ct", new_head): "1787666913",
                ("show", "-s", "--format=%cI", new_head):
                    "2026-08-25T14:08:33+00:00",
            }
            return answers[args]

        with mock.patch.object(tool, "git_text", side_effect=audited_git):
            reviewed = tool.review_source_head_advance(
                build, manifest, pathlib.Path("audited-common.git"), new_head
            )

        self.assertEqual(reviewed["relation"], "forward")
        self.assertEqual(reviewed["old_head"], old_head)
        self.assertEqual(reviewed["new_head"], new_head)
        self.assertEqual(reviewed["merge_base"], old_head)
        self.assertEqual(reviewed["forward_commit_count"], 658)
        self.assertEqual(reviewed["reverse_commit_count"], 0)
        self.assertEqual(reviewed["kernel_version"], new_version)
        self.assertEqual(reviewed["source_date_epoch"], 1787666913)
        self.assertEqual(reviewed["source_date_iso8601"], "2026-08-25T14:08:33Z")
        self.assertEqual(
            reviewed["source_build_date"], "2026-08-25 14:08:33 UTC"
        )
        self.assertEqual(
            reviewed["manifest_transition"]["changed_projects"],
            ["kernel/common"],
        )
        self.assertEqual(
            reviewed["manifest_transition"]["unchanged_project_count"], 10
        )
        self.assertEqual(reviewed["resolved_manifest"]["project_count"], 11)
        self.assertEqual(
            reviewed["resolved_manifest"]["path"],
            f".github/config/manifests/android12-{new_version}-lts-head.xml",
        )
        self.assertIn(f'revision="{new_head}"', reviewed["resolved_manifest_xml"])
        self.assertNotIn(f'revision="{old_head}"', reviewed["resolved_manifest_xml"])
        tampered = deepcopy(reviewed)
        tampered["manifest_transition"]["new_path"] = "../../outside.xml"
        tampered["resolved_manifest"]["path"] = "../../outside.xml"
        with self.assertRaisesRegex(
            tool.RefreshError, "resolved manifest paths are inconsistent"
        ):
            tool.validate_source_transition(tampered, build, applied=False)

    def test_source_head_retarget_rejects_branch_movement_during_audit(self):
        tool = load_tool()
        build = BUILD_SCRIPT.read_text()
        manifest = (
            ROOT / tool.resolved_manifest_identity(build)["path"]
        ).read_bytes()
        first_head = "d" * 40
        moved_head = "9" * 40
        reviewed = {
            "relation": "forward",
            "old_head": tool.one_assignment(build, "SELECTED_HEAD_COMMIT"),
            "new_head": first_head,
        }
        with mock.patch.object(
            tool, "ls_remote", side_effect=[first_head, moved_head]
        ), mock.patch.object(
            tool, "fetch_source_audit_repository"
        ), mock.patch.object(
            tool, "review_source_head_advance", return_value=reviewed
        ), self.assertRaisesRegex(
            tool.RefreshError, "moved during source retarget review"
        ):
            tool.discover_source_head_transition(
                build, manifest, self.work / "source-audit.git"
            )

    def test_source_retarget_rejects_unbounded_backward_or_version_regression(self):
        tool = load_tool()
        build = BUILD_SCRIPT.read_text()
        old_head = tool.one_assignment(build, "SELECTED_HEAD_COMMIT")
        new_head = "d" * 40
        new_sublevel, _new_version = synthetic_forward_version(tool, build)
        old_sublevel = int(tool.one_assignment(build, "SUBLEVEL"))
        manifest = (
            ROOT / tool.resolved_manifest_identity(build)["path"]
        ).read_bytes()
        base_answers = {
            ("merge-base", old_head, new_head): old_head,
            ("rev-list", "--count", f"{old_head}..{new_head}"): "658",
            ("rev-list", "--count", f"{new_head}..{old_head}"): "0",
            ("show", f"{new_head}:Makefile"): (
                f"VERSION = 5\nPATCHLEVEL = 10\nSUBLEVEL = {new_sublevel}\n"
                "EXTRAVERSION =\n"
            ),
            ("show", "-s", "--format=%ct", new_head): "1787666913",
            ("show", "-s", "--format=%cI", new_head):
                "2026-08-25T14:08:33+00:00",
        }
        mutations = (
            (
                "unbounded",
                ("rev-list", "--count", f"{old_head}..{new_head}"),
                str(tool.MAX_SOURCE_FORWARD_COMMITS + 1),
                "bounded forward",
            ),
            (
                "backward",
                ("rev-list", "--count", f"{new_head}..{old_head}"),
                "1",
                "bounded forward",
            ),
            (
                "unrelated",
                ("merge-base", old_head, new_head),
                "9" * 40,
                "bounded forward",
            ),
            (
                "version regression",
                ("show", f"{new_head}:Makefile"),
                f"VERSION = 5\nPATCHLEVEL = 10\nSUBLEVEL = {old_sublevel - 1}\n"
                "EXTRAVERSION =\n",
                "version/family drifted",
            ),
        )
        for label, key, value, message in mutations:
            answers = dict(base_answers)
            answers[key] = value
            with self.subTest(label=label), mock.patch.object(
                tool,
                "git_text",
                side_effect=lambda _repository, *args, values=answers: values[args],
            ), self.assertRaisesRegex(tool.RefreshError, message):
                tool.review_source_head_advance(
                    build,
                    manifest,
                    pathlib.Path("audited-common.git"),
                    new_head,
                )

    def test_source_retarget_rejects_unrelated_manifest_project_drift(self):
        tool = load_tool()
        build = BUILD_SCRIPT.read_text()
        old_head = tool.one_assignment(build, "SELECTED_HEAD_COMMIT")
        new_head = "d" * 40
        original = (
            ROOT / tool.resolved_manifest_identity(build)["path"]
        ).read_bytes()
        candidate = original.replace(old_head.encode(), new_head.encode(), 1)
        unrelated_old = b"dbfab7e0de2e04316b526ef938b1140d7a5fd40d"
        candidate = candidate.replace(unrelated_old, ("9" * 40).encode(), 1)
        with self.assertRaisesRegex(
            tool.RefreshError, "unexpected manifest projects"
        ):
            tool.prove_source_manifest_project_scope(
                original,
                candidate,
                old_head,
                new_head,
                "refs/heads/android12-5.10-lts",
            )

    def test_source_retarget_rejects_version_family_kmi_or_toolchain_drift(self):
        tool = load_tool()
        build_text = BUILD_SCRIPT.read_text()
        old_sublevel = int(tool.one_assignment(build_text, "SUBLEVEL"))
        new_sublevel, new_version = synthetic_forward_version(tool, build_text)
        old_version = f"5.10.{old_sublevel}"
        reviewed = {
            "old_kernel_version": old_version,
            "kernel_version": new_version,
            "old_sublevel": old_sublevel,
            "sublevel": new_sublevel,
        }
        mutations = (
            ("family", "TARGET_VERSION", "android12-5.10", "android13-5.10"),
            (
                "version",
                "SELECTED_KERNEL_VERSION",
                old_version,
                f"5.10.{old_sublevel + 1}",
            ),
            ("kmi", "KMI_GENERATION", "9", "10"),
            (
                "toolchain",
                "TOOLCHAIN_NAME",
                "zyc-clang-17.0.0-20230725",
                "clang-r510928",
            ),
            (
                "host-clang",
                "HOST_CC_COMMAND",
                "env PATH=/usr/bin:/bin /usr/bin/clang",
                "env PATH=/usr/bin:/bin /usr/bin/gcc",
            ),
            ("lto", "LTO_MODE", "full", "thin"),
        )
        for label, name, old, new in mutations:
            build = tool.replace_assignment(BUILD_SCRIPT.read_text(), name, old, new)
            with self.subTest(label=label), self.assertRaisesRegex(
                tool.RefreshError,
                "version/family/KMI/toolchain boundary drifted",
            ):
                tool.validated_source_target_boundary(build, reviewed)

    def test_source_retarget_accepts_current_host_tuple_and_rejects_identity_drift(self):
        tool = load_tool()
        build = BUILD_SCRIPT.read_text()
        sublevel = int(tool.one_assignment(build, "SUBLEVEL"))
        reviewed = {"old_kernel_version": f"5.10.{sublevel}",
                    "kernel_version": f"5.10.{sublevel}",
                    "old_sublevel": sublevel, "sublevel": sublevel}
        tool.validated_source_target_boundary(build, reviewed)
        historical = run701_plan()['source_transition']['target_boundary']
        for name in ('HOST_CLANG_SHA256', 'HOST_CLANGXX_SHA256', 'HOST_LLD_SHA256',
                     'HOST_CLANG_VERSION', 'HOST_LLD_VERSION'):
            current = tool.one_assignment(build, name)
            for replacement in (historical[name.lower()], 'unexpected-identity'):
                with self.subTest(name=name, replacement=replacement):
                    mutated = tool.replace_assignment(build, name, current, replacement)
                    with self.assertRaisesRegex(tool.RefreshError, 'boundary drifted'):
                        tool.validated_source_target_boundary(mutated, reviewed)

    def test_source_retarget_materializes_every_candidate_contract_atomically(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        old = f.root/tool.resolved_manifest_identity(f.text)['path']
        plan = f.apply()
        manifest = tool.resolved_manifest_identity(f.build.read_text())
        new = f.root/manifest['path']
        self.assertNotEqual(old, new)
        self.assertFalse(old.exists())
        self.assertEqual(tool.sha256_bytes(new.read_bytes()), manifest['sha256'])
        self.assertEqual(tool.one_assignment(f.build.read_text(), 'SELECTED_HEAD_COMMIT'), f.head)
        tool.validate_plan(plan, f.build.read_text(), expected_component_pins='new')

    def test_cleanup_allowlist_is_an_exact_source_derived_contract(self):
        tool = load_tool()
        build = BUILD_SCRIPT.read_text()
        expected = tool.source_derived_contract(build)["cleanup_allowlist"]
        self.assertEqual(
            tool.one_assignment(build, "CLEANUP_BUILD_DIR_ALLOWLIST"), expected
        )
        self.assertIn(
            '"$CLEANUP_BUILD_DIR_ALLOWLIST")',
            build.split("cleanup_build_dir() {", 1)[1].split("\n}", 1)[0],
        )

    def test_reviewed_kernelsu_blobs_derive_from_exact_audited_tree_records(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        self.assertEqual(tool.reprove_root_source(f.root), tool.source_proof())

    def test_reviewed_kernelsu_blob_gate_rejects_fixture_tampering(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        original = f.blob
        for target in ('kernel/Kbuild', 'kernel/tools/susfs_compat.mk', 'kernel/runtime/ksud_integration.c'):
            def corrupt(repo, commit, path):
                raw, proof = original(repo, commit, path)
                if path == target: raw += b'changed'
                return raw, {'sha256': tool.sha256_bytes(raw)}
            with self.subTest(path=target), mock.patch.object(tool.refresh_source_contract, 'blob', side_effect=corrupt):
                with self.assertRaises((ValueError, RuntimeError)): tool.reprove_root_source(f.root)

    pass

    def test_refresh_evidence_separates_source_from_patchlevel_baseline(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        plan = f.apply()
        self.assertNotEqual(plan['selected_source']['selected_head_commit'], tool.one_assignment(f.text, 'PATCHLEVEL_BASELINE_PEELED_COMMIT'))
        self.assertEqual(tool.one_assignment(f.build.read_text(), 'PATCHLEVEL_BASELINE_PEELED_COMMIT'), tool.one_assignment(f.text, 'PATCHLEVEL_BASELINE_PEELED_COMMIT'))

    def test_refresh_approval_evidence_accepts_only_pending_or_frozen_states(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        plan = f.apply()
        text = f.build.read_text()
        pending = tool.pending_refresh_approval(plan)
        tool.validate_refresh_approval_evidence(pending, plan, plan_path=f.plan_path, build_text=text, pending_approval=pending)
        for key in pending:
            bad = deepcopy(pending); bad[key] = 'changed'
            with self.subTest(key=key), self.assertRaises(tool.RefreshError):
                tool.validate_refresh_approval_evidence(bad, plan, plan_path=f.plan_path, build_text=text, pending_approval=pending)
        f.freeze(f.calibration(plan))
        tool.validate_refresh_approval_evidence(json.loads(f.approval.read_text()), plan, plan_path=f.plan_path,
            build_text=f.build.read_text(), pending_approval=pending)

    def test_refresh_approval_validator_forbids_historical_git_object_lookups(self):
        tool = load_tool()
        source = inspect.getsource(tool.validate_refresh_approval_evidence)
        for forbidden in (
            "repository_root",
            "subprocess",
            "git_text",
            "rev-list",
            "cat-file",
            '"git"',
            "'git'",
            '["git"',
            "run(",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)

    def test_frozen_approval_validates_when_candidate_object_is_absent(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        plan = f.apply()
        result = f.calibration(plan)
        f.freeze(result)
        text = f.build.read_text()
        approval = json.loads(f.approval.read_text())
        tool.validate_refresh_approval_evidence(approval, plan, plan_path=f.plan_path, build_text=text, pending_approval=tool.pending_refresh_approval(plan))
        tool.validate_calibration_binding(approval, text, tool.calibration_bindings(f.validator.read_text()))
        with mock.patch.object(tool, 'run', side_effect=AssertionError('Git object lookup forbidden')):
            tool.validate_refresh_approval_evidence(approval, plan, plan_path=f.plan_path,
                build_text=text, pending_approval=tool.pending_refresh_approval(plan))

    def test_pending_refresh_approval_tracks_plan_base_transition(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        first = f.apply()
        f.text = f.build.read_text()
        f.component = tool.one_assignment(f.text, 'ANYKERNEL_COMMIT')
        f.base = '9'*40
        second = f.discover('rebind-audit')
        self.assertTrue(tool.apply_plan(f.build, f.validator, f.plan_path, f.approval, second))
        self.assertNotEqual(first['base_repository_commit'], second['base_repository_commit'])
        approval = json.loads(f.approval.read_text())
        self.assertEqual(approval, tool.pending_refresh_approval(second))

    def test_patchlevel_baseline_uses_one_bounded_exact_tag_lookup(self):
        tool = load_tool()
        tag_ref = "refs/tags/android12-5.10-2026-07_r1"
        tag_object = "4a15a046faa686fdb28a2f85de422e670f8f85ff"
        peeled_commit = "b14525331e0d5d335b037d6ed17d40424ed47b0a"
        response = mock.Mock(
            stdout=(
                f"{tag_object}\t{tag_ref}\n"
                f"{peeled_commit}\t{tag_ref}^{{}}\n"
            ).encode()
        )
        with mock.patch.object(tool, "run", return_value=response) as run:
            tool.assert_patchlevel_baseline_current(BUILD_SCRIPT.read_text())
        run.assert_called_once_with(
            [
                "git",
                "ls-remote",
                "https://android.googlesource.com/kernel/common",
                tag_ref,
                f"{tag_ref}^{{}}",
            ]
        )

        moved = mock.Mock(
            stdout=(
                f"{'0' * 40}\t{tag_ref}\n"
                f"{peeled_commit}\t{tag_ref}^{{}}\n"
            ).encode()
        )
        with mock.patch.object(tool, "run", return_value=moved):
            with self.assertRaises(tool.RefreshError):
                tool.assert_patchlevel_baseline_current(BUILD_SCRIPT.read_text())

        broad = BUILD_SCRIPT.read_text().replace(
            'readonly PATCHLEVEL_BASELINE_TAG="android12-5.10-2026-07_r1"',
            'readonly PATCHLEVEL_BASELINE_TAG="*"',
        ).replace(
            'readonly PATCHLEVEL_BASELINE_TAG_REF="refs/tags/android12-5.10-2026-07_r1"',
            'readonly PATCHLEVEL_BASELINE_TAG_REF="refs/tags/*"',
        )
        with mock.patch.object(tool, "run") as run:
            with self.assertRaises(tool.RefreshError):
                tool.assert_patchlevel_baseline_current(broad)
        run.assert_not_called()

    def test_discover_marks_pending_calibration_changed_with_unchanged_refs(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12', unchanged=True)
        plan = f.discover()
        self.assertTrue(all(item['old'] == item['new'] for item in plan['components'].values()))
        self.assertTrue(plan['changes_detected'])
        self.assertTrue(plan['calibration_required'])
        self.assertTrue(tool.apply_plan(f.build, f.validator, f.plan_path, f.approval, plan))

    def test_nomount_stale_calibration_discovers_and_applies_with_unchanged_refs(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        plan = f.apply()
        result = f.calibration(plan)
        f.freeze(result)
        text = f.build.read_text()
        approval = json.loads(f.approval.read_text())
        tool.validate_refresh_approval_evidence(approval, plan, plan_path=f.plan_path, build_text=text, pending_approval=tool.pending_refresh_approval(plan))
        tool.validate_calibration_binding(approval, text, tool.calibration_bindings(f.validator.read_text()))
        binding = tool.calibration_bindings(f.validator.read_text())
        bad = deepcopy(approval); bad['nomount']['commit'] = 'b'*40
        with self.assertRaises(tool.RefreshError): tool.validate_calibration_binding(bad, text, binding)
        self.assertFalse(tool.calibration_is_stale(text))

    def test_discover_preserves_alternate_patch_workspace_through_final_validation(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        original = tool.susfs_patch_contract.load_contract
        with mock.patch.object(tool.susfs_patch_contract, 'load_contract', wraps=original) as load:
            plan = f.discover()
        self.assertIn(mock.call(f.root), load.call_args_list)
        self.assertEqual(plan['susfs_patches'], original(f.root))
        (f.root/'.github/config/susfs-patches.json').write_text('{}')
        with self.assertRaises(tool.susfs_patch_contract.ContractError): f.discover('bad-audit')


    def test_android12_integrity_sync_does_not_own_android15_pipeline(self):
        tool = load_tool()
        self.assertEqual(tool.sync_integrity_hashes.__code__.co_argcount, 2)
        self.assertNotIn("pipeline_test", tool.defaults(ROOT))

    pass

    def test_approved_pending_calibration_apply_syncs_validator_integrity_owner(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        plan = f.apply()
        self.assertTrue(tool.calibration_is_pending(f.build.read_text()))
        self.assertEqual(tool.one_assignment(f.validator.read_text(), 'EXPECTED_BUILD_SCRIPT_SHA256'), tool.sha256_bytes(f.build.read_bytes()))

    def test_validator_integrity_owner_remains_unique_and_well_formed(self):
        tool = load_tool()
        validator_hash = "2" * 64
        validator = f'readonly EXPECTED_BUILD_SCRIPT_SHA256="{validator_hash}"\n'
        with self.assertRaisesRegex(
            tool.RefreshError,
            "expected exactly one readonly assignment for EXPECTED_BUILD_SCRIPT_SHA256",
        ):
            tool.sync_integrity_hashes("build\n", validator + validator)
        malformed = validator.replace(validator_hash, "not-a-sha256")
        with self.assertRaisesRegex(
            tool.RefreshError, "validator build-script hash is malformed"
        ):
            tool.sync_integrity_hashes("build\n", malformed)

    def test_build_checks_patchlevel_baseline_only_during_pre_build_freshness(self):
        build = BUILD_SCRIPT.read_text()
        freshness = build.split("assert_latest_component_refs() {", 1)[1].split(
            "\n}", 1
        )[0]
        self.assertIn('if [[ "$phase" == "pre_build" ]]; then', freshness)
        self.assertEqual(
            freshness.count("assert_remote_tag_identity patchlevel-baseline"), 1
        )
        self.assertIn('"$PATCHLEVEL_BASELINE_TAG_REF"', freshness)
        self.assertIn('"$PATCHLEVEL_BASELINE_TAG_OBJECT"', freshness)
        self.assertIn('"$PATCHLEVEL_BASELINE_PEELED_COMMIT"', freshness)

    def test_apply_and_freeze_roll_back_failures_and_update_integrity_contracts(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        plan = f.discover()
        paths = (f.build, f.validator, f.plan_path, f.approval)
        before = {p: p.read_bytes() if p.exists() else None for p in paths}
        original = tool.atomic_write
        count = 0
        def fail(path, raw):
            nonlocal count
            count += 1
            if count == 2: raise OSError('injected')
            return original(path, raw)
        with mock.patch.object(tool, 'atomic_write', side_effect=fail), self.assertRaises(OSError):
            tool.apply_plan(*paths, plan)
        for path, raw in before.items():
            self.assertEqual(path.read_bytes() if path.exists() else None, raw)
        self.assertTrue(tool.apply_plan(*paths, plan))
        result = f.calibration(plan)
        before = {p: p.read_bytes() for p in paths}
        count = 0
        with mock.patch.object(tool, 'atomic_write', side_effect=fail), self.assertRaises(OSError): f.freeze(result)
        for path, raw in before.items(): self.assertEqual(path.read_bytes(), raw)
        f.freeze(result)
        tool.validate_calibration_binding(json.loads(f.approval.read_text()), f.build.read_text(), tool.calibration_bindings(f.validator.read_text()))

    def test_invalid_plan_and_calibration_are_rejected_without_partial_writes(self):
        tool = load_tool()
        build = self.work / "build-gki-5.10.sh"
        validator = self.work / "validate-host-build.sh"
        report = self.work / "report.json"
        approval = self.work / "approval.json"
        build.write_text('readonly KERNELSU_COMMIT="' + '1' * 40 + '"\n')
        validator.write_text('unchanged\n')
        before = (build.read_bytes(), validator.read_bytes())
        with self.assertRaises(tool.RefreshError):
            tool.apply_plan(
                build,
                validator,
                report,
                approval,
                {"schema_version": 1, "base_repository_commit": "2" * 40, "components": {}},
            )
        self.assertEqual(before, (build.read_bytes(), validator.read_bytes()))
        self.assertFalse(report.exists())
        self.assertFalse(approval.exists())

    def test_refresh_plan_relation_evidence_is_fail_closed(self):
        tool = load_tool()
        build = BUILD_SCRIPT.read_text()
        tracked = source_transition_plan(tool, build, None)
        tool.validate_plan(tracked, build, expected_component_pins="new")

        def rejected(mutator):
            plan = deepcopy(tracked)
            plan["susfs_patches"] = tool.SUSFS_PATCH_IDENTITY
            plan["policy"]["toolchain"] = tool.CURRENT_TOOLCHAIN_POLICY
            mutator(plan)
            with self.assertRaises(tool.RefreshError):
                tool.validate_plan(plan, build, expected_component_pins="new")

        rejected(lambda plan: plan["components"].update({"UNEXPECTED_COMMIT": {}}))
        rejected(
            lambda plan: plan["components"]["DROIDSPACES_COMMIT"].__setitem__(
                "old", "f" * 39
            )
        )
        rejected(
            lambda plan: plan["components"]["DROIDSPACES_COMMIT"].pop("new_tree")
        )
        rejected(
            lambda plan: plan["components"]["DROIDSPACES_COMMIT"].__setitem__(
                "relation", "backward"
            )
        )

        forward = deepcopy(tracked)
        forward["susfs_patches"] = tool.bakasu_contract.patches(tracked["kernelsu"])
        forward["policy"]["toolchain"] = tool.CURRENT_TOOLCHAIN_POLICY
        current_pin = tool.one_assignment(build, "DROIDSPACES_COMMIT")
        old_pin = "1" * 40 if current_pin != "1" * 40 else "2" * 40
        forward["components"]["DROIDSPACES_COMMIT"].update(
            {
                "old": old_pin,
                "new": current_pin,
                "old_tree": "3" * 40,
                "new_tree": "4" * 40,
                "new_subject": "synthetic forward relation",
                "changed_paths": ["M\tsynthetic-forward-path"],
                "relation": "forward",
                "forward_commit_count": 1,
            }
        )
        forward["changes_detected"] = forward["calibration_required"] = (
            tracked["calibration_required"]
            or tool.calibration_required_for_components(forward["components"])
        )
        tool.validate_plan(forward, build, expected_component_pins="new")
        for bad_count in (None, 0, -1, True):
            rejected_plan = deepcopy(forward)
            rejected_plan["components"]["DROIDSPACES_COMMIT"][
                "forward_commit_count"
            ] = bad_count
            with self.assertRaises(tool.RefreshError):
                tool.validate_plan(
                    rejected_plan, build, expected_component_pins="new"
                )

        equivalent_tree = deepcopy(tracked)
        equivalent_tree["susfs_patches"] = tool.bakasu_contract.patches(tracked["kernelsu"])
        equivalent_tree["policy"]["toolchain"] = tool.CURRENT_TOOLCHAIN_POLICY
        item = equivalent_tree["components"]["ANYKERNEL_COMMIT"]
        item["old_tree"] = item["new_tree"]
        item.update(
            {
                "old": "f" * 40,
                "relation": "equivalent-tree",
                "changed_paths": [],
                "forward_commit_count": None,
            }
        )
        equivalent_tree["changes_detected"] = equivalent_tree["calibration_required"] = (
            tracked["calibration_required"]
            or tool.calibration_required_for_components(equivalent_tree["components"])
        )
        tool.validate_plan(
            equivalent_tree, build, expected_component_pins="new"
        )
        item["new_tree"] = "e" * 40
        with self.assertRaises(tool.RefreshError):
            tool.validate_plan(
                equivalent_tree, build, expected_component_pins="new"
            )

        self.assert_kernelsu_relation_evidence_is_fail_closed(tool, tracked, build)
        forbidden = deepcopy(tracked)
        forbidden["policy"]["toolchain"] = tool.CURRENT_TOOLCHAIN_POLICY
        item = forbidden["components"]["DROIDSPACES_COMMIT"]
        item.update(
            {
                "relation": "equivalent-integrated-kernel-tree",
                "forward_commit_count": None,
                "old_integrated_kernel_tree": "d" * 40,
                "new_integrated_kernel_tree": "d" * 40,
            }
        )
        with self.assertRaises(tool.RefreshError):
            tool.validate_plan(forbidden, build, expected_component_pins="new")

    def assert_kernelsu_relation_evidence_is_fail_closed(self, tool, tracked, build):
        tool.validate_plan(tracked, build, expected_component_pins="new")
        for field, bad_value in (
            ("old_base", "0" * 40),
            ("changed_paths_sha256", "0" * 64),
            ("new_integrated_kernel_tree", "0" * 40),
            ("setup_blob", "0" * 40),
            ("new_apk_sign_blob", "0" * 40),
            ("lkm_bootstrap_blob", "0" * 40),
            ("base_forward_commit_count", -1),
        ):
            changed = deepcopy(tracked)
            changed["policy"]["toolchain"] = tool.CURRENT_TOOLCHAIN_POLICY
            changed["components"]["KERNELSU_COMMIT"][field] = bad_value
            with self.subTest(field=field, bad_value=bad_value), self.assertRaises(
                tool.RefreshError
            ):
                tool.validate_plan(changed, build, expected_component_pins="new")

    def test_relation_negative_mutations_reject_valid_base_counts_including_five(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        plan = f.discover()
        for count in (1, 5, 9):
            candidate = deepcopy(plan)
            candidate['components']['ANYKERNEL_COMMIT']['forward_commit_count'] = count
            tool.validate_plan(candidate, f.text)
            for bad_count in (0, -1, True, None):
                bad = deepcopy(candidate); bad['components']['ANYKERNEL_COMMIT']['forward_commit_count'] = bad_count
                with self.subTest(count=count, bad=bad_count), self.assertRaises(tool.RefreshError):
                    tool.validate_plan(bad, f.text)

    def test_semantic_kernel_patches_tip_is_reported_unchanged_without_calibration(self):
        tool = load_tool()
        pinned, live = "1" * 40, "a" * 40
        with mock.patch.object(
            tool.kernel_patches_freshness, "pinned_commits",
            return_value={"android12-5.10": pinned, "android15-6.6": pinned},
        ), mock.patch.object(
            tool.kernel_patches_freshness, "select_refresh_pin", return_value=pinned
        ) as semantic, mock.patch.object(tool, "run"):
            normalized = tool.retain_kernel_patches_pin_if_semantically_current(
                pathlib.Path("audit.git"), "https://example.invalid/repo", pinned, live, ROOT
            )
        self.assertEqual(normalized, pinned)
        semantic.assert_called_once_with(pathlib.Path("audit.git"), live, ROOT, "android12-5.10")
        components = {name: {"old": pinned, "new": pinned} for name in tool.COMPONENTS}
        self.assertFalse(any(item["old"] != item["new"] for item in components.values()))
        self.assertFalse(tool.calibration_required_for_components(components))

    def test_no_semantic_kernelsu_tuple_retention_hook_remains(self):
        tool = load_tool()
        self.assertFalse(
            hasattr(tool, "retain_kernelsu_pins_if_semantically_current")
        )

    def test_future_kernelsu_movement_uses_coherent_forward_audit(self):
        from tests.bakasu_producer_fixture import producer
        tool = load_tool()
        f = producer(self, 'a12')
        plan = f.discover()
        self.assertEqual(plan['components']['KERNELSU_COMMIT'], plan['root_selection']['component'])
        self.assertFalse(any('Baka' in url or 'Next' in url for url, ref in f.queries))
        for side in ('old', 'new'):
            bad = deepcopy(plan); bad['components']['KERNELSU_COMMIT'][side] = 'b'*40
            with self.assertRaises(tool.RefreshError): tool.validate_plan(bad, f.text)

    def test_writes_and_rollback_keep_the_file_mode(self):
        tool = load_tool()
        script = self.work / "build.sh"
        removed = self.work / "removed.sh"
        for path in (script, removed):
            path.write_bytes(b"old")
            path.chmod(0o755)
        tool.atomic_write(script, b"new")
        self.assertEqual(script.stat().st_mode & 0o7777, 0o755)
        with self.assertRaises(tool.RefreshError):
            tool.transactional_write({script: b"newer"}, deletions=(removed, self.work / "absent"))
        self.assertEqual(script.read_bytes(), b"new")
        self.assertEqual(removed.read_bytes(), b"old")
        for path in (script, removed):
            self.assertEqual(path.stat().st_mode & 0o7777, 0o755)

    def test_multi_file_transaction_rolls_back_after_a_write_failure(self):
        tool = load_tool()
        first = self.work / "first"
        second = self.work / "second"
        first.write_bytes(b"old-first")
        second.write_bytes(b"old-second")
        real_atomic_write = tool.atomic_write
        calls = 0

        def fail_second(path, data):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("injected second-write failure")
            return real_atomic_write(path, data)

        with mock.patch.object(tool, "atomic_write", side_effect=fail_second):
            with self.assertRaises(OSError):
                tool.transactional_write({first: b"new-first", second: b"new-second"})
        self.assertEqual(first.read_bytes(), b"old-first")
        self.assertEqual(second.read_bytes(), b"old-second")

    def test_plan_and_calibration_provenance_must_match_live_execution(self):
        tool = load_tool()
        commit = "a" * 40
        tool.validate_plan_repository_commit(
            {"base_repository_commit": commit}, commit
        )
        tool.validate_calibration_source(
            "forgejo-refresh-run-77-commit-" + commit, commit, "77"
        )
        with self.assertRaises(tool.RefreshError):
            tool.validate_plan_repository_commit(
                {"base_repository_commit": "b" * 40}, commit
            )
        with self.assertRaises(tool.RefreshError):
            tool.validate_calibration_source(
                "forgejo-refresh-run-77-commit-" + "b" * 40, commit, "77"
            )
        with self.assertRaises(tool.RefreshError):
            tool.validate_calibration_source(
                "forgejo-refresh-run-78-commit-" + commit, commit, "77"
            )

    pass

    def test_calibration_bbg_attestation_stays_in_owned_build_root(self):
        build = BUILD_SCRIPT.read_text()
        self.assertIn(
            'readonly BBG_SOURCE_CONTRACT_STAGED="${BUILD_DIR}/${OUTPUT_NAME%.zip}.bbg-source-contract.json"',
            build,
        )
        setup = build.split("setup_bbg() {", 1)[1].split("\n}", 1)[0]
        self.assertIn('"$BBG_SOURCE_CONTRACT_STAGED"', setup)
        self.assertNotIn('"$BBG_SOURCE_CONTRACT"', setup)
        publish = 'publish_file_no_clobber "$BBG_SOURCE_CONTRACT_STAGED" "$BBG_SOURCE_CONTRACT"'
        self.assertEqual(build.count(publish), 1)
        provenance = build.split("write_provenance_manifest() {", 1)[1].rsplit(
            "\n}\n\nmain() {", 1
        )[0]
        self.assertIn(publish, provenance)
        self.assertLess(provenance.index('mv "$staged_manifest" "$OUTPUT_PROVENANCE"'), provenance.index(publish))
        self.assertLess(provenance.index(publish), provenance.index('"$BBG_CONTRACT_TOOL" runtime-template'))

    def test_bbg_attestation_publication_is_exclusive_nofollow_and_byte_exact(self):
        build = BUILD_SCRIPT.read_text()
        start = build.index("publish_file_no_clobber() {")
        end = build.index("\n}\n\n", start) + 2
        function = build[start:end]
        root = pathlib.Path(os.environ.get("GKI_TEST_DISK_ROOT", os.environ["TMPDIR"])) / f"bbg-publish-{uuid.uuid4().hex}"
        root.mkdir(mode=0o700)

        def invoke(source, destination):
            script = (
                "set -Eeuo pipefail\n"
                "die() { printf 'ERROR: %s\\n' \"$*\" >&2; exit 1; }\n"
                + function
                + "\npublish_file_no_clobber \"$1\" \"$2\"\n"
            )
            return subprocess.run(
                ["bash", "-c", script, "bash", str(source), str(destination)],
                text=True,
                capture_output=True,
            )

        try:
            source = root / "source.json"
            source.write_bytes(b"exact-attestation\n")
            destination = root / "published.json"
            result = invoke(source, destination)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(destination.read_bytes(), source.read_bytes())
            self.assertEqual(destination.stat().st_mode & 0o777, 0o600)

            destination.write_bytes(b"must-survive\n")
            result = invoke(source, destination)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(destination.read_bytes(), b"must-survive\n")

            target = root / "target"
            target.write_bytes(b"target-must-survive\n")
            destination.unlink()
            destination.symlink_to(target)
            result = invoke(source, destination)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(target.read_bytes(), b"target-must-survive\n")

            destination.unlink()
            destination.symlink_to(root / "absent")
            result = invoke(source, destination)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(destination.is_symlink())

            destination.unlink()
            source_link = root / "source-link"
            source_link.symlink_to(source)
            result = invoke(source_link, destination)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(destination.exists())
        finally:
            shutil.rmtree(root)

    pass

    pass

    pass

    pass

    pass

    pass

    pass

    pass

    pass

    pass

    def test_correlate_child_cli_emits_only_live_run_593_decimal_id(self):
        final_sha = "55c32cbb9c61e207c328da77df3b298cd12c7542"
        ready_branch = "automation/android12-5.10-ready-592-1"
        plan_sha256 = (
            "a8386f6232b6ae6efe522b706e21b796"
            "510af01b3cfcdc76b1d3d51539cc0723"
        )
        runs_path = self.work / "run-592-correlated-children.json"
        runs_path.write_text(json.dumps({"workflow_runs": [{
            "id": 593,
            "workflow_id": "build-gki.yml",
            "commit_sha": final_sha,
            "prettyref": ready_branch,
            "event_payload": json.dumps({
                "inputs": {
                    "calibration_performed": "true",
                    "expected_commit": final_sha,
                    "parent_run_id": "592",
                    "refresh_changed": "true",
                    "refresh_plan_sha256": plan_sha256,
                },
                "ref": "refs/heads/" + ready_branch,
            }),
            "status": "cancelled",
        }]}))
        command = [
            "python3", str(TOOL), "--root", str(ROOT), "correlate-child",
            "--runs", str(runs_path), "--before-run-id", "592",
            "--final-sha", final_sha, "--ready-branch", ready_branch,
            "--parent-run-id", "592", "--plan-sha256", plan_sha256,
            "--refresh-changed", "true", "--calibration-performed", "true",
        ]

        correlated = subprocess.run(command, check=False, capture_output=True, text=True)

        self.assertEqual(correlated.returncode, 0, correlated.stderr)
        self.assertRegex(correlated.stdout, r"\A[0-9]+\n\Z")
        self.assertEqual(correlated.stdout, "593\n")

        no_match = subprocess.run(
            ["594" if value == "592" and index == 8 else value
             for index, value in enumerate(command)],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(no_match.returncode, 0, no_match.stderr)
        self.assertEqual(no_match.stdout, "")

    pass

    pass

    def test_build_script_emits_structured_calibration_result_before_abort(self):
        text = BUILD_SCRIPT.read_text()
        self.assertIn("GKI_CALIBRATION_RESULT_FILE", text)
        for field in load_tool().CURRENT_HOST_CONTRACT:
            constant = field.upper()
            self.assertIn(f'CAL_{constant}="${constant}"', text)
        self.assertIn('"host_contract": host_contract', text)
        self.assertIn('plan.get("host_contract") != host_contract', text)
        main = text[text.index('\nmain() {'):]
        self.assertLess(main.index('preflight_host_compilers'), main.index('verify_compiled_outputs'))
        self.assertIn("write_calibration_result", text)
        self.assertLess(
            text.index("write_calibration_result"),
            text.index("ERROR: experimental ZyC Clang 17 calibration required"),
        )
        self.assertIn("exit 86", text)
        for field in (
            '"schema_version": 1',
            '"kind": "android12-gki-calibration"',
            '"candidate_repository_commit"',
            '"base_repository_commit"',
            '"refresh_plan_sha256"',
            '"forgejo_run_id"',
            '"forgejo_run_attempt"',
            '"freshness"',
            '"terminal_reason": "calibration-sentinel"',
            '"publishable": False',
        ):
            self.assertIn(field, text)


if __name__ == "__main__":
    unittest.main()
