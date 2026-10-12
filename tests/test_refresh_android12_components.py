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
try:
    from tests import official_freshness_fixture as freshness_fixture
except ImportError:
    import official_freshness_fixture as freshness_fixture

TOOL = ROOT / "tools/refresh_android12_components.py"
BUILD_SCRIPT = ROOT / "build-gki-5.10.sh"
WILD_UPSTREAM_TEST = ROOT / "tests/test_wild_upstream_contract.py"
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


class RefreshPlanSha256ContractTests(freshness_fixture.SyntheticFreshnessMixin, unittest.TestCase):
    RUN_583_PLAN_SHA256 = (
        "cf389acc319cd369693516ed6b6782fb9a7679b8d0307d95f42707b297366b4d"
    )

    def test_consuming_validator_with_unset_scratch_environment(self):
        tool = load_tool()
        baseline, environment = active_refresh_evidence_sources(self, tool)
        unset = {key: value for key, value in os.environ.items()
                 if key not in ('TMPDIR', 'PYTHONPYCACHEPREFIX')}
        with mock.patch.dict(os.environ, unset, clear=True):
            result = run_refresh_source_evidence_validator(
                ROOT / 'tests/validate-host-build.sh', baseline['build'],
                baseline['report'], baseline['approval'], environment=environment)
            self.assertNotIn('TMPDIR', os.environ)
            self.assertNotIn('PYTHONPYCACHEPREFIX', os.environ)
        self.assertEqual(result.returncode == 0, "host_contract" in json.loads(baseline["report"].read_text()), result.stderr)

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
        tool = load_tool()
        baseline, validation_environment = active_refresh_evidence_sources(self, tool)
        host_bound = "host_contract" in json.loads(baseline["report"].read_text())
        if host_bound:
            assert_refresh_evidence_contract(
                self,
                tool,
                baseline["build"],
                baseline["report"],
                baseline["approval"],
                environment=validation_environment,
            )
        result = run_refresh_source_evidence_validator(
            ROOT / "tests/validate-host-build.sh",
            baseline["build"],
            baseline["report"],
            baseline["approval"],
            environment=validation_environment,
        )
        self.assertEqual(result.returncode == 0, host_bound, result.stderr)

    def test_promoted_live_hashes_are_bound_to_calibration_evidence(self):
        tool = load_tool()
        baseline = committed_refresh_evidence_sources(self, tool, "HEAD")

        def replace_hash(state, name, value):
            build_text = state["build"].read_text()
            state["build"].write_text(
                tool.replace_assignment(
                    build_text,
                    name,
                    tool.one_assignment(build_text, name),
                    value,
                )
            )

        def tamper_calibration_sha256(state):
            approval = json.loads(state["approval"].read_bytes())
            approval["calibration_sha256"] = "f" * 64
            state["approval"].write_text(
                json.dumps(approval, indent=2, sort_keys=True) + "\n"
            )

        tampered_states = {
            "image-hash-drift": lambda state: replace_hash(
                state, "EXPECTED_NORMAL_IMAGE_SHA256", "a" * 64
            ),
            "config-hash-drift": lambda state: replace_hash(
                state, "EXPECTED_NORMALIZED_CONFIG_SHA256", "b" * 64
            ),
            "mixed-hash-drift": lambda state: (
                replace_hash(state, "EXPECTED_NORMAL_IMAGE_SHA256", "c" * 64),
                replace_hash(
                    state, "EXPECTED_NORMALIZED_CONFIG_SHA256", "d" * 64
                ),
            ),
            "calibration-binding": tamper_calibration_sha256,
        }
        for name, tamper in tampered_states.items():
            state = copied_refresh_evidence_state(
                self, tool, f"promoted-live-calibration-{name}", baseline
            )
            tamper(state)
            with self.subTest(helper=name), self.assertRaises(AssertionError):
                assert_refresh_evidence_contract(
                    self,
                    tool,
                    state["build"],
                    state["report"],
                    state["approval"],
                    environment={},
                )
            result = run_refresh_source_evidence_validator(
                ROOT / "tests/validate-host-build.sh",
                state["build"],
                state["report"],
                state["approval"],
                environment={},
            )
            with self.subTest(name=name, stderr=result.stderr):
                self.assertNotEqual(result.returncode, 0)








def pending_build_text(tool, build_text):
    pending_source = tool.pending_calibration_source(build_text)
    current_source = tool.one_assignment(build_text, "CONFIG_HASH_CALIBRATION_SOURCE")
    if current_source != pending_source:
        build_text = tool.replace_assignment(
            build_text,
            "CONFIG_HASH_CALIBRATION_SOURCE",
            current_source,
            pending_source,
        )
    for name in (
        "EXPECTED_NORMAL_IMAGE_SHA256",
        "EXPECTED_NORMALIZED_CONFIG_SHA256",
    ):
        current = tool.one_assignment(build_text, name)
        if current != "0" * 64:
            build_text = tool.replace_assignment(build_text, name, current, "0" * 64)
    return build_text


def canonical_pending_approval(tool, build_text):
    plan = json.loads(
        (ROOT / "reproducibility/latest-component-refresh.json").read_text()
    )
    return tool.pending_refresh_approval(plan)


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
    components = {}
    tracked = json.loads(
        (ROOT / "reproducibility/latest-component-refresh.json").read_text()
    )
    for constant, metadata in tool.COMPONENTS.items():
        pin = tool.one_assignment(build_text, constant)
        tracked_item = tracked["components"][constant]
        tree = tracked_item["new_tree"]
        components[constant] = {
            **metadata,
            "old": pin,
            "new": pin,
            "relation": "unchanged",
            "old_tree": tree,
            "new_tree": tree,
            "new_subject": tracked_item["new_subject"],
            "changed_paths": [],
            "forward_commit_count": 0,
        }
    candidate = tool.retarget_build_contract(build_text, transition) if transition else build_text
    current_tag = tool.one_assignment(build_text, "KERNELSU_TAG")
    current_tag_object = tool.one_assignment(build_text, "KERNELSU_TAG_OBJECT")
    current_tag_commit = tool.one_assignment(build_text, "KERNELSU_TAG_COMMIT")
    required = bool(transition) or tool.calibration_is_pending(build_text) or tool.calibration_is_stale(build_text)
    plan = {
        "host_contract": tool.current_host_contract(build_text),
        "schema_version": 1,
        "nomount": tool.nomount_identity(),
        "susfs_patches": tool.SUSFS_PATCH_IDENTITY,
        "base_repository_commit": "7" * 40,
        "calibration_required": required,
        "changes_detected": required,
        "policy": {
            "selected_source": ("pinned-live-lts-head-bounded-forward-retarget" if transition else "pinned-live-lts-head-fail-if-branch-advances"),
            "component_updates": "review-moving-refs-without-changing-source",
            "calibration": "selected-source-dependent-fail-closed",
            "rewrites": "fail-closed-for-human-review",
            "toolchain": tool.CURRENT_TOOLCHAIN_POLICY,
        },
        "components": components,
        "kernelsu": {
            "merge_base": tool.one_assignment(build_text, "KERNELSU_BASE_COMMIT"),
            "current_tag": current_tag,
            "current_tag_object": current_tag_object,
            "current_tag_commit": current_tag_commit,
            "version_tag": current_tag,
            "version_tag_object": current_tag_object,
            "version_tag_commit": current_tag_commit,
            "expected_version": int(
                tool.one_assignment(build_text, "EXPECTED_KERNELSU_VERSION")
            ),
        },
        "selected_source": tool.selected_source_identity(candidate),
        "resolved_manifest": tool.resolved_manifest_identity(candidate),
        **({"source_transition": transition} if transition else {}),
    }
    if modern:
        plan.update(schema_version=2, nomount_transition={
            "old": plan["nomount"], "new": plan["nomount"], "audit": None})
        plan[tool.official_freshness.FIELD] = freshness_fixture.reprove(plan)
    tool.validate_plan(plan, build_text)
    return plan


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


class RefreshAndroid12OwnedFixtureRegression(freshness_fixture.SyntheticFreshnessMixin, unittest.TestCase):

    def test_apply_plan_atomically_updates_owned_component_pin_fixture(self):
        tool = load_tool()
        defaults = tool.defaults(ROOT)
        paths = {
            name: _MemoryPath(defaults[name].read_text())
            for name in (
                "build",
                "validator",
                "report",
                "approval",
            )
        }
        fixture = _MemoryPath(WILD_UPSTREAM_TEST.read_text())

        build_text = paths["build"].read_text()
        old_source = tool.one_assignment(build_text, "KERNELSU_COMMIT")
        old_base = tool.one_assignment(build_text, "KERNELSU_BASE_COMMIT")
        old_version = tool.one_assignment(build_text, "EXPECTED_KERNELSU_VERSION")
        new_source = "8" * 40
        new_base = "9" * 40
        new_version = str(int(old_version) + 1)
        plan = json.loads(paths["report"].read_text())
        plan["nomount"] = tool.nomount_identity()
        if plan["schema_version"] == 2:
            plan["nomount_transition"] = {"old": plan["nomount"], "new": plan["nomount"], "audit": None}
        plan["susfs_patches"] = tool.SUSFS_PATCH_IDENTITY
        plan.pop("source_transition", None)
        plan["changes_detected"] = True
        plan["calibration_required"] = True
        for constant, item in plan["components"].items():
            current = tool.one_assignment(build_text, constant)
            item["old"] = current
            item["new"] = current
        for name in ("TAG", "TAG_OBJECT", "TAG_COMMIT"):
            current = tool.one_assignment(build_text, f"KERNELSU_{name}")
            key = name.lower()
            plan["kernelsu"][f"current_{key}"] = current
            plan["kernelsu"][f"version_{key}"] = current
        plan["kernelsu"]["merge_base"] = old_base
        plan["kernelsu"]["expected_version"] = int(old_version)
        self.assertEqual(
            tool.retarget_owned_component_contract_text(
                fixture.read_text(), build_text, plan
            ),
            fixture.read_text(),
        )

        plan["components"]["KERNELSU_COMMIT"]["new"] = new_source
        plan["components"]["KERNELSU_BASE_COMMIT"]["new"] = new_base
        plan["kernelsu"]["merge_base"] = new_base
        plan["kernelsu"]["expected_version"] = int(new_version)
        item = plan["components"]["KERNELSU_COMMIT"]
        if "official_sync_remote_head" in item:
            item["official_sync_remote_head"] = new_base
        plan[tool.official_freshness.FIELD] = freshness_fixture.reprove(plan)

        with mock.patch.object(tool, "validate_plan"), mock.patch.object(
            tool, "transactional_write"
        ) as transactional_write, nomount_observation(tool, plan["nomount_transition"]["new"]["commit"]):
            self.assertTrue(
                tool.apply_plan(
                    paths["build"],
                    paths["validator"],
                    paths["report"],
                    paths["approval"],
                    plan,
                    wild_upstream_contract_path=fixture,
                )
            )

        updates = transactional_write.call_args.args[0]
        fixture_text = updates[fixture].decode()
        self.assertIn(f'ANDROID12_SOURCE_COMMIT = "{new_source}"', fixture_text)
        self.assertIn(f'ANDROID12_BASE_COMMIT = "{new_base}"', fixture_text)
        self.assertIn(f"ANDROID12_VERSION = {new_version}", fixture_text)
        self.assertNotIn(f'ANDROID12_SOURCE_COMMIT = "{old_source}"', fixture_text)
        self.assertNotIn(f'ANDROID12_BASE_COMMIT = "{old_base}"', fixture_text)
        self.assertNotIn(f"ANDROID12_VERSION = {old_version}", fixture_text)




class RefreshAndroid12ComponentsContract(freshness_fixture.SyntheticFreshnessMixin, unittest.TestCase):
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
        tool = load_tool()
        original_build = BUILD_SCRIPT.read_text()
        old_head = tool.one_assignment(original_build, "SELECTED_HEAD_COMMIT")
        new_head = "d" * 40
        new_sublevel, _new_version = synthetic_forward_version(
            tool, original_build
        )
        manifest_relative = tool.resolved_manifest_identity(original_build)["path"]
        manifest = (ROOT / manifest_relative).read_bytes()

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
            transition = tool.review_source_head_advance(
                original_build,
                manifest,
                pathlib.Path("audited-common.git"),
                new_head,
            )
        plan = source_transition_plan(tool, original_build, transition, modern=True)

        workspace = self.work / "candidate"
        workspace.mkdir()
        paths = tool.defaults(workspace)
        copy_paths = {
            "build",
            "validator",
            "report",
            "approval",
            "release_resolver_test",
            "wild_upstream_test",
        }
        for name in copy_paths:
            source = tool.defaults(ROOT)[name]
            paths[name].parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, paths[name])
        old_manifest_copy = workspace / manifest_relative
        old_manifest_copy.parent.mkdir(parents=True, exist_ok=True)
        old_manifest_copy.write_bytes(manifest)
        source_contract_paths = tuple(
            paths[name]
            for name in (
                    "release_resolver_test",
                    )
        )
        wild_upstream_bytes = paths["wild_upstream_test"].read_bytes()

        with nomount_observation(tool, plan["nomount_transition"]["new"]["commit"]):
            self.assertTrue(
                tool.apply_plan(
                    paths["build"],
                    paths["validator"],
                    paths["report"],
                    paths["approval"],
                    plan,
                    source_contract_paths=source_contract_paths,
                    wild_upstream_contract_path=paths["wild_upstream_test"],
                )
            )
        candidate_build = paths["build"].read_text()
        self.assertEqual(
            tool.one_assignment(candidate_build, "SELECTED_HEAD_COMMIT"), new_head
        )
        self.assertEqual(
            tool.selected_source_identity(candidate_build), plan["selected_source"]
        )
        self.assertEqual(
            tool.resolved_manifest_identity(candidate_build),
            plan["resolved_manifest"],
        )
        self.assertEqual(
            tool.one_assignment(candidate_build, "CLEANUP_BUILD_DIR_ALLOWLIST"),
            tool.source_derived_contract(candidate_build)["cleanup_allowlist"],
        )
        self.assertTrue(tool.calibration_is_pending(candidate_build))
        new_manifest_copy = workspace / plan["resolved_manifest"]["path"]
        self.assertFalse(old_manifest_copy.exists())
        self.assertEqual(
            hashlib.sha256(new_manifest_copy.read_bytes()).hexdigest(),
            plan["resolved_manifest"]["sha256"],
        )
        tool.validate_plan(plan, candidate_build, expected_component_pins="new")
        self.assertEqual(json.loads(paths["report"].read_text()), plan)
        self.assertEqual(
            json.loads(paths["approval"].read_text()),
            tool.pending_refresh_approval(plan),
        )
        self.assertNotIn(
            transition["old_kernel_version"], paths["validator"].read_text()
        )
        for path in source_contract_paths:
            text = path.read_text()
            self.assertNotIn(old_head, text, path)
            self.assertNotIn(old_head[:7], text, path)
            self.assertNotIn(transition["old_kernel_version"], text, path)
            self.assertNotIn(
                transition["manifest_transition"]["old_path"], text, path
            )
        self.assertEqual(
            paths["wild_upstream_test"].read_bytes(), wild_upstream_bytes
        )

        # A second advance consumes the first generated manifest and identities.
        next_head = "e" * 40
        next_sublevel = new_sublevel + 1
        next_epoch = transition["source_date_epoch"] + 60
        answers = {
            ("merge-base", new_head, next_head): new_head,
            ("rev-list", "--count", f"{new_head}..{next_head}"): "1",
            ("rev-list", "--count", f"{next_head}..{new_head}"): "0",
            ("show", f"{next_head}:Makefile"): f"VERSION = 5\nPATCHLEVEL = 10\nSUBLEVEL = {next_sublevel}\nEXTRAVERSION =\n",
            ("show", "-s", "--format=%ct", next_head): str(next_epoch),
            ("show", "-s", "--format=%cI", next_head): datetime.fromtimestamp(next_epoch, timezone.utc).isoformat(),
        }
        with mock.patch.object(tool, "git_text", side_effect=lambda _repo, *args: answers[args]):
            following = tool.review_source_head_advance(candidate_build, new_manifest_copy.read_bytes(), self.work, next_head)
        plan = source_transition_plan(tool, candidate_build, following, modern=True)
        with nomount_observation(tool, plan["nomount_transition"]["new"]["commit"]):
            self.assertTrue(tool.apply_plan(paths["build"], paths["validator"], paths["report"], paths["approval"], plan,
                source_contract_paths=source_contract_paths, wild_upstream_contract_path=paths["wild_upstream_test"]))
        candidate_build = paths["build"].read_text()
        tool.validate_plan(plan, candidate_build, expected_component_pins="new")
        self.assertFalse(new_manifest_copy.exists())
        self.assertEqual(tool.one_assignment(candidate_build, "SUBLEVEL"), str(next_sublevel))
        with mock.patch.object(tool, "ls_remote", return_value=next_head), mock.patch.object(tool, "fetch_source_audit_repository") as fetch:
            self.assertIsNone(tool.discover_source_head_transition(candidate_build,
                (workspace / plan["resolved_manifest"]["path"]).read_bytes(), self.work / "no-change.git"))
            fetch.assert_not_called()

        # Retained source-review labels must use this family's reviewed pair.
        from tests.test_nomount_refresh import modern
        shared = workspace / ".github/config/nomount.json"
        later = modern(plan["nomount"])
        later["kernel_source_tree"] = "b" * 40
        shared.write_text(json.dumps(later))
        with mock.patch.object(tool, "NOMOUNT_CONTRACT", shared):
            self.assertTrue(tool.calibration_is_stale(candidate_build))
            tool.validate_plan(plan, candidate_build, expected_component_pins="new")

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
        tool = load_tool()
        with mock.patch.object(
            tool, "git_text", side_effect=audited_kernelsu_fixture_rev_parse
        ):
            evidence = tool.reviewed_kernelsu_blob_evidence(
                pathlib.Path("audited-kernelsu.git"),
                AUDITED_KERNELSU_OLD,
                AUDITED_KERNELSU_NEW,
            )
        expected_specs = {
            "setup_blob": f"{AUDITED_KERNELSU_NEW}:kernel/setup.sh",
            "kbuild_blob": f"{AUDITED_KERNELSU_NEW}:kernel/Kbuild",
            "kconfig_blob": f"{AUDITED_KERNELSU_NEW}:kernel/Kconfig",
            "old_apk_sign_blob":
                f"{AUDITED_KERNELSU_OLD}:kernel/manager/apk_sign.c",
            "new_apk_sign_blob":
                f"{AUDITED_KERNELSU_NEW}:kernel/manager/apk_sign.c",
            "lkm_image_blob":
                f"{AUDITED_KERNELSU_NEW}:userspace/ksud/src/lkm_image.rs",
            "lkm_bootstrap_blob":
                f"{AUDITED_KERNELSU_NEW}:userspace/ksud/src/lkm_image_bootstrap.S",
            "lkm_btf_blob":
                f"{AUDITED_KERNELSU_NEW}:userspace/ksud/src/lkm_image_btf.rs",
        }
        self.assertEqual(
            evidence,
            {
                key: audited_kernelsu_fixture_rev_parse(
                    None, "rev-parse", spec
                )
                for key, spec in expected_specs.items()
            },
        )

    def test_reviewed_kernelsu_blob_gate_rejects_fixture_tampering(self):
        tool = load_tool()
        specs = list(AUDITED_KERNELSU_TREE_RECORDS)
        for tampered_spec in specs:
            def tampered_rev_parse(repository, *args):
                oid = audited_kernelsu_fixture_rev_parse(repository, *args)
                return "0" * 40 if args[1] == tampered_spec else oid

            with self.subTest(spec=tampered_spec), mock.patch.object(
                tool, "git_text", side_effect=tampered_rev_parse
            ), self.assertRaisesRegex(
                tool.RefreshError,
                "blob evidence differs from the exact reviewed commits",
            ):
                tool.reviewed_kernelsu_blob_evidence(
                    pathlib.Path("audited-kernelsu.git"),
                    AUDITED_KERNELSU_OLD,
                    AUDITED_KERNELSU_NEW,
                )
        with mock.patch.object(tool, "git_text") as git_text_mock, \
                self.assertRaisesRegex(
                    tool.RefreshError, "not for the exact reviewed commits"
                ):
            tool.reviewed_kernelsu_blob_evidence(
                pathlib.Path("audited-kernelsu.git"),
                "0" * 40,
                AUDITED_KERNELSU_NEW,
            )
        git_text_mock.assert_not_called()


    def test_refresh_evidence_separates_source_from_patchlevel_baseline(self):
        tool = load_tool()
        plan_path = ROOT / "reproducibility/latest-component-refresh.json"
        approval_path = ROOT / "reproducibility/latest-component-refresh-approval.json"
        if "host_contract" not in json.loads(plan_path.read_text()):
            tool.validate_refresh_baseline_migration(plan_path.read_bytes(), approval_path.read_bytes(),
                BUILD_SCRIPT.read_text(), plan_path=plan_path,
                bindings=tool.calibration_bindings((ROOT/'tests/validate-host-build.sh').read_text()))
        else:
            assert_refresh_evidence_contract(self, tool, BUILD_SCRIPT, plan_path, approval_path)
        self.assertEqual(
            tool.CURRENT_TOOLCHAIN_POLICY,
            "immutable-experimental-zyc-clang-17.0.0-20230725-fulllto",
        )

    def test_refresh_approval_evidence_accepts_only_pending_or_frozen_states(self):
        tool = load_tool()
        build = BUILD_SCRIPT.read_text()
        pending_build = pending_build_text(tool, build)
        tracked_plan_path = ROOT / "reproducibility/latest-component-refresh.json"
        tracked_plan = json.loads(tracked_plan_path.read_text())
        tracked_approval = json.loads(
            (ROOT / "reproducibility/latest-component-refresh-approval.json").read_text()
        )
        pending = canonical_pending_approval(tool, pending_build)
        pending_plan = {**tracked_plan, "nomount": tool.nomount_identity()}
        pending_plan_path = self.work / "pending-current-pair-plan.json"
        pending_plan_path.write_text(json.dumps(pending_plan))
        tool.validate_refresh_approval_evidence(
            pending,
            pending_plan,
            plan_path=pending_plan_path,
            build_text=pending_build,
            pending_approval=pending,
        )
        tool.validate_refresh_approval_evidence(
            tracked_approval,
            tracked_plan,
            plan_path=tracked_plan_path,
            build_text=build,
            pending_approval=pending,
        )

        candidate = "d" * 40
        base = "e" * 40
        plan = {
            "base_repository_commit": base,
            "selected_source": tool.selected_source_identity(pending_build),
            "resolved_manifest": tool.resolved_manifest_identity(pending_build),
        }
        plan_path = self.work / "latest-component-refresh.json"
        plan_path.write_text(json.dumps(plan, sort_keys=True) + "\n")
        run_id = 377
        frozen_source = f"forgejo-refresh-run-{run_id}-commit-{candidate}"
        frozen_build = tool.replace_assignment(
            pending_build,
            "CONFIG_HASH_CALIBRATION_SOURCE",
            tool.pending_calibration_source(pending_build),
            frozen_source,
        )
        for name, value in (
            ("EXPECTED_NORMAL_IMAGE_SHA256", "1a" * 32),
            ("EXPECTED_NORMALIZED_CONFIG_SHA256", "3c" * 32),
        ):
            frozen_build = tool.replace_assignment(
                frozen_build, name, "0" * 64, value
            )
        frozen = {
            "schema_version": 1,
            "approving_actor": "forgejo.actor-1",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": run_id,
            "candidate_parent_commit": base,
            "candidate_repository_commit": candidate,
            "refresh_plan_sha256": hashlib.sha256(plan_path.read_bytes()).hexdigest(),
            "calibration_sha256": "4d" * 32,
            "selected_source": plan["selected_source"],
            "resolved_manifest": plan["resolved_manifest"],
        }
        frozen_kwargs = {
            "plan_path": plan_path,
            "build_text": frozen_build,
            "pending_approval": pending,
        }
        tool.validate_refresh_approval_evidence(frozen, plan, **frozen_kwargs)
        direct_build = tool.replace_assignment(
            frozen_build,
            "CONFIG_HASH_CALIBRATION_SOURCE",
            frozen_source,
            f"forgejo-run-{run_id}-{candidate}",
        )
        tool.validate_refresh_approval_evidence(
            frozen,
            plan,
            plan_path=plan_path,
            build_text=direct_build,
            pending_approval=pending,
        )

        def rejected(approval, *, candidate_build=frozen_build):
            with self.assertRaises(tool.RefreshError):
                tool.validate_refresh_approval_evidence(
                    approval,
                    plan,
                    plan_path=plan_path,
                    build_text=candidate_build,
                    pending_approval=pending,
                )

        pending_extra = deepcopy(pending)
        pending_extra["unexpected"] = True
        rejected(pending_extra, candidate_build=pending_build)
        rejected(pending, candidate_build=frozen_build)

        malformed = []
        extra = deepcopy(frozen)
        extra["unexpected"] = True
        malformed.append(extra)
        missing = deepcopy(frozen)
        missing.pop("calibration_sha256")
        malformed.append(missing)
        missing_parent = deepcopy(frozen)
        missing_parent.pop("candidate_parent_commit")
        malformed.append(missing_parent)
        for field, value in (
            ("schema_version", True),
            ("approving_actor", None),
            ("approving_actor", "invalid/actor"),
            ("forgejo_run_id", True),
            ("forgejo_run_attempt", 0),
            ("candidate_parent_commit", "0" * 39),
            ("candidate_parent_commit", "0" * 40),
            ("candidate_parent_commit", candidate),
            ("candidate_repository_commit", "0" * 39),
            ("candidate_repository_commit", "0" * 40),
            ("refresh_plan_sha256", "0" * 64),
            ("refresh_plan_sha256", "f" * 64),
            ("calibration_sha256", None),
            ("selected_source", None),
            ("resolved_manifest", None),
        ):
            item = deepcopy(frozen)
            item[field] = value
            malformed.append(item)
        for item in malformed:
            rejected(item)

        zero_hash_build = tool.replace_assignment(
            frozen_build,
            "EXPECTED_NORMAL_IMAGE_SHA256",
            "1a" * 32,
            "0" * 64,
        )
        rejected(frozen, candidate_build=zero_hash_build)
        wrong_source_build = tool.replace_assignment(
            frozen_build,
            "CONFIG_HASH_CALIBRATION_SOURCE",
            frozen_source,
            "forgejo-refresh-run-378-commit-" + candidate,
        )
        rejected(frozen, candidate_build=wrong_source_build)

        wrong_parent_plan = deepcopy(plan)
        wrong_parent_plan["base_repository_commit"] = "f" * 40
        plan_path.write_text(json.dumps(wrong_parent_plan, sort_keys=True) + "\n")
        wrong_parent_approval = deepcopy(frozen)
        wrong_parent_approval["refresh_plan_sha256"] = hashlib.sha256(
            plan_path.read_bytes()
        ).hexdigest()
        with self.assertRaises(tool.RefreshError):
            tool.validate_refresh_approval_evidence(
                wrong_parent_approval,
                wrong_parent_plan,
                plan_path=plan_path,
                build_text=frozen_build,
                pending_approval=pending,
            )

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
        tool = load_tool()
        repository = self.work / "object-independent-repository"
        repository.mkdir(mode=0o700)
        subprocess.run(
            ["git", "init", "--quiet", str(repository)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        candidate = "d" * 40
        candidate_parent = "e" * 40
        absent = subprocess.run(
            ["git", "-C", str(repository), "cat-file", "-e", candidate + "^{commit}"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.assertNotEqual(absent.returncode, 0)

        build = pending_build_text(tool, BUILD_SCRIPT.read_text())
        run_id = 377
        source = f"forgejo-refresh-run-{run_id}-commit-{candidate}"
        build = tool.replace_assignment(
            build,
            "CONFIG_HASH_CALIBRATION_SOURCE",
            tool.pending_calibration_source(build),
            source,
        )
        for name, value in (
            ("EXPECTED_NORMAL_IMAGE_SHA256", "1a" * 32),
            ("EXPECTED_NORMALIZED_CONFIG_SHA256", "3c" * 32),
        ):
            build = tool.replace_assignment(build, name, "0" * 64, value)
        plan = {
            "base_repository_commit": candidate_parent,
            "selected_source": tool.selected_source_identity(build),
            "resolved_manifest": tool.resolved_manifest_identity(build),
        }
        plan_path = repository / "latest-component-refresh.json"
        plan_path.write_text(json.dumps(plan, sort_keys=True) + "\n")
        approval = {
            "schema_version": 1,
            "approving_actor": "forgejo.actor-1",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": run_id,
            "candidate_parent_commit": candidate_parent,
            "candidate_repository_commit": candidate,
            "refresh_plan_sha256": hashlib.sha256(plan_path.read_bytes()).hexdigest(),
            "calibration_sha256": "4d" * 32,
            "selected_source": plan["selected_source"],
            "resolved_manifest": plan["resolved_manifest"],
        }
        original_directory = pathlib.Path.cwd()
        try:
            os.chdir(repository)
            with mock.patch.object(
                tool,
                "run",
                side_effect=AssertionError("approval validation attempted a command"),
            ):
                tool.validate_refresh_approval_evidence(
                    approval,
                    plan,
                    plan_path=plan_path,
                    build_text=build,
                    pending_approval=tool.pending_refresh_approval(plan),
                )
        finally:
            os.chdir(original_directory)

    def test_pending_refresh_approval_tracks_plan_base_transition(self):
        tool = load_tool()
        pending_build = pending_build_text(tool, BUILD_SCRIPT.read_text())
        tracked_plan = json.loads(
            (ROOT / "reproducibility/latest-component-refresh.json").read_text()
        )
        transitioned_plan = deepcopy(tracked_plan)
        transitioned_plan["nomount"] = tool.nomount_identity()
        transitioned_plan["base_repository_commit"] = tool.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"]
        ).stdout.decode().strip()
        plan_path = self.work / "latest-component-refresh.json"
        plan_path.write_text(json.dumps(transitioned_plan, sort_keys=True) + "\n")

        pending = tool.pending_refresh_approval(transitioned_plan)
        tool.validate_refresh_approval_evidence(
            pending,
            transitioned_plan,
            plan_path=plan_path,
            build_text=pending_build,
            pending_approval=pending,
        )

        mismatched = deepcopy(pending)
        mismatched["base_repository_commit"] = (
            "f" * 40
            if transitioned_plan["base_repository_commit"] != "f" * 40
            else "e" * 40
        )
        self.assertNotEqual(
            mismatched["base_repository_commit"],
            transitioned_plan["base_repository_commit"],
        )
        with self.assertRaises(tool.RefreshError):
            tool.validate_refresh_approval_evidence(
                mismatched,
                transitioned_plan,
                plan_path=plan_path,
                build_text=pending_build,
                pending_approval=pending,
            )

        validator = (ROOT / "tests/validate-host-build.sh").read_text()
        self.assertIn(
            'pending_approval = tool.pending_refresh_approval(plan)',
            validator,
        )
        self.assertNotIn(
            '"base_repository_commit": "3335751a3b4e208fda5acad533ef01e86b6aa04f"',
            validator,
        )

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
        self.check_unchanged_refs_recalibration(stale=False)

    def test_nomount_stale_calibration_discovers_and_applies_with_unchanged_refs(self):
        self.check_unchanged_refs_recalibration(stale=True)

    def test_discover_preserves_alternate_patch_workspace_through_final_validation(self):
        self.check_unchanged_refs_recalibration(stale=False, alternate=True)

    def check_unchanged_refs_recalibration(self, *, stale, alternate=False):
        tool = load_tool()
        build = self.work / "build-gki-5.10.sh"
        initial = pending_build_text(tool, BUILD_SCRIPT.read_text())
        if stale:
            initial = tool.replace_assignment(
                initial, "CONFIG_HASH_CALIBRATION_SOURCE", tool.pending_calibration_source(initial),
                "forgejo-refresh-run-635-commit-bfdcb68d2852fd5158334692314684cd8f8c35ed",
            )
            for name in ("EXPECTED_NORMAL_IMAGE_SHA256", "EXPECTED_NORMALIZED_CONFIG_SHA256"):
                initial = tool.replace_assignment(initial, name, "0" * 64, "a" * 64)
        build.write_text(initial)
        manifest_relative = tool.resolved_manifest_identity(build.read_text())["path"]
        manifest_copy = self.work / manifest_relative
        manifest_copy.parent.mkdir(parents=True)
        manifest_copy.write_bytes((ROOT / manifest_relative).read_bytes())
        # Discovery must validate the caller's source workspace, including patches.
        for relative in [tool.susfs_patch_contract.CONTRACT_PATH,
                         *(p['path'] for p in tool.SUSFS_PATCH_IDENTITY['patches'])]:
            destination = self.work / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((ROOT / relative).read_bytes())
        local_contract = tool.susfs_patch_contract.load_contract(self.work)
        if alternate:
            for item in local_contract['patches']:
                path = self.work / item['path']
                raw = path.read_bytes().replace(b'Subject: [PATCH]', b'Subject: [PATCH caller]')
                path.write_bytes(raw)
                item['sha256'] = tool.susfs_patch_contract.digest(raw)
            (self.work / tool.susfs_patch_contract.CONTRACT_PATH).write_text(json.dumps(local_contract))
        audit = self.work / "audit"
        output = self.work / "plan.json"
        build_text = build.read_text()
        live = {
            (item["url"], item["ref"]): tool.one_assignment(build_text, constant)
            for constant, item in tool.COMPONENTS.items()
        }
        pair = tool.nomount_identity()
        (self.work / '.github/config/nomount.json').write_text(json.dumps(pair))
        asset = self.work / pair['module_asset_path']
        asset.parent.mkdir(parents=True)
        asset.write_bytes(pathlib.Path(os.environ["GKI_TEST_NOMOUNT_ASSET"]).read_bytes())
        live[(pair['repository'], pair['source_ref'])] = pair['commit']
        live[(
            tool.COMMON_URL,
            tool.one_assignment(build_text, "SOURCE_BRANCH_REF"),
        )] = tool.one_assignment(build_text, "SELECTED_HEAD_COMMIT")
        live[(
            tool.MANIFEST_URL,
            "refs/heads/" + tool.one_assignment(build_text, "MANIFEST_BRANCH"),
        )] = tool.one_assignment(build_text, "MANIFEST_HEAD")
        ksu_base = tool.one_assignment(build_text, "KERNELSU_BASE_COMMIT")
        ksu_tag = tool.one_assignment(build_text, "KERNELSU_TAG")
        ksu_tag_object = tool.one_assignment(build_text, "KERNELSU_TAG_OBJECT")
        ksu_tag_commit = tool.one_assignment(build_text, "KERNELSU_TAG_COMMIT")
        expected_version = tool.one_assignment(build_text, "EXPECTED_KERNELSU_VERSION")
        live[(
            tool.KERNELSU_OFFICIAL_SYNC_FIXED["repository"],
            "refs/heads/dev",
        )] = ksu_base

        def git_text(_repository, *args):
            if args == ("describe", "--tags", "--abbrev=0", ksu_base):
                return ksu_tag
            if args == ("rev-parse", f"refs/tags/{ksu_tag}"):
                return ksu_tag_object
            if args == ("rev-parse", f"refs/tags/{ksu_tag}^{{commit}}"):
                return ksu_tag_commit
            if args == ("merge-base", tool.one_assignment(build_text, "KERNELSU_COMMIT"), ksu_base):
                return ksu_base
            if args == ("rev-list", "--count", ksu_base):
                return str(int(expected_version) - 30000)
            self.fail(f"unexpected git_text call: {args}")

        real_subprocess_run = subprocess.run

        def command(command, **_kwargs):
            if command[0] == "findmnt" or command[:2] == ["git", "patch-id"]:
                return real_subprocess_run(command, **_kwargs)
            stdout = b""
            if command[-2:] == ["rev-parse", "HEAD"]:
                stdout = ("9" * 40 + "\n").encode()
            return mock.Mock(stdout=stdout, stderr=b"", returncode=0)

        with (
            mock.patch.object(tool, "ensure_disk_backed"),
            mock.patch.object(tool, "assert_resolved_manifest_exact"),
            mock.patch.object(tool, "assert_patchlevel_baseline_current") as baseline_check,
            mock.patch.object(tool, "ls_remote", side_effect=lambda url, ref: live[(url, ref)]),
            mock.patch.object(tool.susfs_patch_contract, "discover", return_value=local_contract),
            mock.patch.object(tool.susfs_patch_contract, "verify_applicability", return_value={"test_only": True}), mock.patch.object(tool.refresh_source_contract, "audit", return_value={"test_only": True}),
            mock.patch.object(tool.susfs_patch_contract, "remote_head", return_value=tool.SUSFS_PATCH_IDENTITY["commit"]),
            mock.patch.object(tool, "fetch_audit_repository"),
            mock.patch.object(
                tool,
                "verify_official_kernelsu_base",
                return_value={
                    "official_sync_repository": tool.KERNELSU_OFFICIAL_SYNC_FIXED["repository"],
                    "official_sync_ref": "refs/heads/dev",
                    "official_sync_remote_head": ksu_base,
                    tool.official_freshness.FIELD: freshness_fixture.evidence(
                        live[(tool.COMPONENTS["KERNELSU_COMMIT"]["url"], tool.COMPONENTS["KERNELSU_COMMIT"]["ref"])], ksu_base,
                        {"version": int(expected_version), "tag": ksu_tag, "tag_object": ksu_tag_object, "tag_commit": ksu_tag_commit}),
                },
            ),
            mock.patch.object(
                tool,
                "relation_for",
                return_value=(
                    "unchanged",
                    {
                        "old_tree": "a" * 40,
                        "new_tree": "a" * 40,
                        "new_subject": "unchanged",
                        "changed_paths": [],
                        "forward_commit_count": 0,
                    },
                ),
            ),
            mock.patch.object(tool, "git_text", side_effect=git_text),
            mock.patch.object(
                tool,
                "remote_tag_identity",
                return_value=(ksu_tag_object, ksu_tag_commit),
            ),
            mock.patch.object(tool, "run", side_effect=command),
            mock.patch.object(tool.subprocess, "run", side_effect=command),
        ):
            plan = tool.discover(build, audit, output)

        if alternate:
            self.assertEqual(plan["susfs_patches"], local_contract)
            return

        self.assertEqual(tool.calibration_is_pending(build_text), not stale)
        self.assertEqual(tool.calibration_is_stale(build_text), stale)
        self.assertIs(plan["calibration_required"], True)
        self.assertTrue(plan["changes_detected"])
        self.assertTrue(
            all(item["old"] == item["new"] for item in plan["components"].values())
        )
        tool.validate_plan(plan, build_text, expected_component_pins="old")
        tool.validate_plan(plan, build_text, expected_component_pins="new")

        if stale:
            validator = self.work / "validate-host-build.sh"
            validator.write_text(tool.sync_integrity_hashes(
                build_text, (ROOT / "tests/validate-host-build.sh").read_text()
            ))
            report = self.work / "applied-plan.json"
            approval = self.work / "approval.json"
            with nomount_observation(tool, plan["nomount_transition"]["new"]["commit"]):
                self.assertTrue(tool.apply_plan(build, validator, report, approval, plan))
            build_text = build.read_text()
            self.assertTrue(tool.calibration_is_pending(build_text))
            self.assertFalse(tool.calibration_is_stale(build_text))
            self.assertEqual(json.loads(approval.read_text()), tool.pending_refresh_approval(plan))

        frozen_build_text = build_text
        frozen_build_text = tool.replace_assignment(
            frozen_build_text,
            "CONFIG_HASH_CALIBRATION_SOURCE",
            tool.pending_calibration_source(build_text),
            "forgejo-refresh-run-376-commit-" + "8" * 40,
        )
        for name, value in (
            ("EXPECTED_NORMAL_IMAGE_SHA256", "1" * 64),
            ("EXPECTED_NORMALIZED_CONFIG_SHA256", "3" * 64),
        ):
            frozen_build_text = tool.replace_assignment(
                frozen_build_text, name, "0" * 64, value
            )
        self.assertFalse(tool.calibration_is_pending(frozen_build_text))
        tool.validate_plan(plan, frozen_build_text, expected_component_pins="new")
        self.assertIs(plan["changes_detected"], True)

        for malformed in (None, 0, "true"):
            malformed_plan = deepcopy(plan)
            malformed_plan["calibration_required"] = malformed
            with self.assertRaisesRegex(
                tool.RefreshError, "calibration decision is malformed"
            ):
                tool.validate_plan(
                    malformed_plan,
                    frozen_build_text,
                    expected_component_pins="new",
                )
        missing = deepcopy(plan)
        missing.pop("calibration_required")
        with self.assertRaisesRegex(tool.RefreshError, "schema or policy is malformed"):
            tool.validate_plan(missing, frozen_build_text, expected_component_pins="new")

        false_plan = deepcopy(plan)
        false_plan["calibration_required"] = False
        with self.assertRaisesRegex(
            tool.RefreshError, "calibration decision is inconsistent"
        ):
            tool.validate_plan(false_plan, build_text, expected_component_pins="old")
        with self.assertRaisesRegex(
            tool.RefreshError, "change decision is inconsistent"
        ):
            tool.validate_plan(
                false_plan, frozen_build_text, expected_component_pins="new"
            )

        incoherent_build_text = tool.replace_assignment(
            build_text,
            "EXPECTED_NORMAL_IMAGE_SHA256",
            "0" * 64,
            "1" * 64,
        )
        with self.assertRaisesRegex(
            tool.RefreshError, "calibration pending state is incoherent"
        ):
            tool.validate_plan(
                plan, incoherent_build_text, expected_component_pins="new"
            )
        self.assertEqual(baseline_check.call_count, 2)

    def test_android12_integrity_sync_does_not_own_android15_pipeline(self):
        tool = load_tool()
        self.assertEqual(tool.sync_integrity_hashes.__code__.co_argcount, 2)
        self.assertNotIn("pipeline_test", tool.defaults(ROOT))


    def test_approved_pending_calibration_apply_syncs_validator_integrity_owner(self):
        tool = load_tool()
        build = self.work / "build-gki-5.10.sh"
        validator = self.work / "validate-host-build.sh"
        report = self.work / "latest-component-refresh.json"
        approval = self.work / "latest-component-refresh-approval.json"
        build.write_text(pending_build_text(tool, BUILD_SCRIPT.read_text()))
        build_text = build.read_text()
        build_hash = hashlib.sha256(build.read_bytes()).hexdigest()
        validator.write_text(
            f'readonly EXPECTED_BUILD_SCRIPT_SHA256="{build_hash}"\n'
        )
        plan = {
            "host_contract": tool.current_host_contract(build.read_text()),
            "schema_version": 1,
            "susfs_patches": tool.SUSFS_PATCH_IDENTITY,
            "nomount": tool.nomount_identity(),
            "base_repository_commit": "7" * 40,
            "calibration_required": True,
            "changes_detected": True,
            "policy": {
                "selected_source": "pinned-live-lts-head-fail-if-branch-advances",
                "component_updates": "review-moving-refs-without-changing-source",
                "calibration": "selected-source-dependent-fail-closed",
                "rewrites": "fail-closed-for-human-review",
                "toolchain": tool.CURRENT_TOOLCHAIN_POLICY,
            },
            "components": {},
            "kernelsu": {
                "expected_version": int(
                    tool.one_assignment(build_text, "EXPECTED_KERNELSU_VERSION")
                ),
                "merge_base": tool.one_assignment(
                    build_text, "KERNELSU_BASE_COMMIT"
                ),
                "current_tag": tool.one_assignment(build_text, "KERNELSU_TAG"),
                "current_tag_object": tool.one_assignment(
                    build_text, "KERNELSU_TAG_OBJECT"
                ),
                "current_tag_commit": tool.one_assignment(
                    build_text, "KERNELSU_TAG_COMMIT"
                ),
                "version_tag": tool.one_assignment(build_text, "KERNELSU_TAG"),
                "version_tag_object": tool.one_assignment(
                    build_text, "KERNELSU_TAG_OBJECT"
                ),
                "version_tag_commit": tool.one_assignment(
                    build_text, "KERNELSU_TAG_COMMIT"
                ),
            },
            "selected_source": tool.selected_source_identity(build_text),
            "resolved_manifest": tool.resolved_manifest_identity(build_text),
        }
        for constant, metadata in tool.COMPONENTS.items():
            commit = tool.one_assignment(build_text, constant)
            plan["components"][constant] = {
                "name": metadata["name"],
                "url": metadata["url"],
                "ref": metadata["ref"],
                "old": commit,
                "new": commit,
                "relation": "unchanged",
                "old_tree": "a" * 40,
                "new_tree": "a" * 40,
                "new_subject": "unchanged pending calibration",
                "changed_paths": [],
                "forward_commit_count": 0,
            }

        self.assertTrue(
            tool.apply_plan(
                build, validator, report, approval, plan
            )
        )
        self.assertEqual(build.read_text(), build_text)
        self.assertIn(build_hash, validator.read_text())
        self.assertEqual(json.loads(report.read_text()), plan)
        self.assertEqual(
            json.loads(approval.read_text()), tool.pending_refresh_approval(plan)
        )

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
        tool = load_tool()
        build = self.work / "build-gki-5.10.sh"
        validator = self.work / "validate-host-build.sh"
        report = self.work / "latest-component-refresh.json"
        approval = self.work / "latest-component-refresh-approval.json"
        build.write_text(
            '\n'.join(
                [
                    'readonly KERNELSU_COMMIT="' + '1' * 40 + '"',
                    'readonly KERNELSU_BASE_COMMIT="' + '2' * 40 + '"',
                    'readonly EXPECTED_KERNELSU_VERSION="33234"',
                    'readonly KERNELSU_TAG="v3.3.0"',
                    'readonly KERNELSU_TAG_OBJECT="' + 'd' * 40 + '"',
                    'readonly KERNELSU_TAG_COMMIT="' + 'd' * 40 + '"',
                    'readonly SUSFS_COMMIT="' + '3' * 40 + '"',
                    'readonly KERNEL_PATCHES_COMMIT="' + '4' * 40 + '"',
                    'readonly ANYKERNEL_COMMIT="' + '5' * 40 + '"',
                    'readonly BASEBAND_GUARD_COMMIT="' + '6' * 40 + '"',
                    'readonly DROIDSPACES_COMMIT="' + '7' * 40 + '"',
                    'readonly SOURCE_MODE="pinned-live-lts-head"',
                    'readonly SOURCE_BRANCH_REF="refs/heads/android12-5.10-lts"',
                    'readonly SELECTED_HEAD_COMMIT="' + '8' * 40 + '"',
                    'readonly SELECTED_KERNEL_VERSION="5.10.266"',
                    'readonly KMI_GENERATION="9"',
                    'readonly PATCHLEVEL_BASELINE_TAG="android12-5.10-2026-07_r1"',
                    'readonly PATCHLEVEL_BASELINE_TAG_REF="refs/tags/android12-5.10-2026-07_r1"',
                    'readonly PATCHLEVEL_BASELINE_TAG_OBJECT="' + 'e' * 40 + '"',
                    'readonly PATCHLEVEL_BASELINE_PEELED_COMMIT="' + 'f' * 40 + '"',
                    'readonly MANIFEST_BRANCH="common-android12-5.10-lts"',
                    'readonly MANIFEST_HEAD="' + 'a' * 40 + '"',
                    'readonly RESOLVED_MANIFEST_RELATIVE_PATH=".github/config/manifests/android12-5.10.266-lts-head.xml"',
                    'readonly RESOLVED_MANIFEST_SHA256="' + 'b' * 64 + '"',
                    'readonly RESOLVED_MANIFEST_PROJECT_COUNT="11"',
                    'readonly FIXED_BUILD_DATE="2026-08-25 14:08:33 UTC"',
                    'readonly FIXED_SOURCE_DATE_EPOCH="1787666913"',
                    'readonly EXPECTED_KERNEL_RELEASE="5.10.266-android12-Wild"',
                    'readonly LTO_MODE="full"',
                    'readonly TOOLCHAIN_NAME="zyc-clang-17.0.0-20230725"',
                    'readonly TOOLCHAIN_REPOSITORY_COMMIT="5015c4dc17e5c46277781a21807c0c1a28f7d363"',
                    'readonly TOOLCHAIN_TREE_SHA256="e66fd7ded36750d7ecef55d7efee922e1b1c344fd8c9712a3dcfd3bd332f30fd"',
                    'readonly TOOLCHAIN_ARCHIVE_SHA256="5ee4f40c6919e3e3fe0dfe8679876eb93c9748edf0b3c6e07cb3488f93efeada"',
                    'readonly TOOLCHAIN_CLANG_SHA256="32d94bde42b9e477f2f52eccd02926ce7666fc8938ee3a595a7173b16cbc958a"',
                    'readonly TOOLCHAIN_LLD_SHA256="e77be47e4b578fdf5c325c9368342840cc139bd444aa2f60aca96112ab29f660"',
                    'readonly TOOLCHAIN_CLANG_VERSION="ZyC clang version 17.0.0 (https://github.com/llvm/llvm-project c669541c969c70190933b4a16384c60de80242c0)"',
                    'readonly TOOLCHAIN_LLD_VERSION="LLD 17.0.0 (compatible with GNU linkers)"',
                    'readonly HOST_CLANG_SHA256="ea47045f5972b743ec57a6757e80cf3ddc652ee38929947051d9598bb489ff24"',
                    'readonly HOST_CLANGXX_SHA256="fdc52142be6e833aceebde32e8bb40217ae1b499db695dc5571117ad589167f8"',
                    'readonly HOST_LLD_SHA256="c6f5310961879d0fca51441ea0ea9aab3c1bbf59110bbe260d857ca732863f3a"',
                    'readonly HOST_CLANG_VERSION="clang version 23.1.1"',
                    'readonly HOST_LLD_VERSION="LLD 23.1.1 (compatible with GNU linkers)"',
                    'readonly HOST_CC_COMMAND="env PATH=/usr/bin:/bin /usr/bin/clang"',
                    'readonly HOST_CXX_COMMAND="env PATH=/usr/bin:/bin /usr/bin/clang++"',
                    'readonly OUTPUT_NAME="gki-a12-5.10.266.zip"',
                    'BUILD_DIR="${GKI_BUILD_ROOT:-${HOST_CACHE_ROOT}/gki/gki-build-5.10.266-lts-head-8888888-zyc-clang17-fulllto}"',
                    'readonly CLEANUP_BUILD_DIR_ALLOWLIST="$BUILD_DIR"',
                    f'readonly CONFIG_HASH_CALIBRATION_SOURCE="{tool.RUN_562_CLEAN_CCACHE_CALIBRATION_SOURCE}"',
                    'readonly CALIBRATION_SHA256="' + '0' * 64 + '"',
                    'readonly EXPECTED_NORMAL_IMAGE_SHA256="' + 'a' * 64 + '"',
                    'readonly EXPECTED_NORMALIZED_CONFIG_SHA256="' + 'c' * 64 + '"',
                    '',
                ]
            )
        )
        old_hash = hashlib.sha256(build.read_bytes()).hexdigest()
        validator.write_text(
            f'readonly EXPECTED_BUILD_SCRIPT_SHA256="{old_hash}"\n'
            + 'require_literal DROIDSPACES_COMMIT="' + '7' * 40 + '"\n'
            + 'require_literal EXPECTED_KERNELSU_VERSION="33234"\n'
            + 'require_literal KERNELSU_TAG="v3.3.0"\n'
            + 'require_literal KERNELSU_TAG_OBJECT="' + 'd' * 40 + '"\n'
            + 'require_literal KERNELSU_TAG_COMMIT="' + 'd' * 40 + '"\n'
        )
        validator.write_text(
            validator.read_text()
            + tool.calibration_binding_region((ROOT / "tests/validate-host-build.sh").read_text())[0] + "\n"
        )
        selected_source = tool.selected_source_identity(build.read_text())
        resolved_manifest = tool.resolved_manifest_identity(build.read_text())
        tool.source_derived_contract(build.read_text())
        plan = {
            "host_contract": tool.current_host_contract(build.read_text()),
            "schema_version": 1,
            "susfs_patches": tool.SUSFS_PATCH_IDENTITY,
            "nomount": tool.nomount_identity(),
            "base_repository_commit": "7" * 40,
            "calibration_required": True,
            "policy": {
                "selected_source": "pinned-live-lts-head-fail-if-branch-advances",
                "component_updates": "review-moving-refs-without-changing-source",
                "calibration": "selected-source-dependent-fail-closed",
                "rewrites": "fail-closed-for-human-review",
                "toolchain": tool.CURRENT_TOOLCHAIN_POLICY,
            },
            "components": {
                "KERNELSU_COMMIT": {"old": "1" * 40, "new": "1" * 40, "relation": "unchanged"},
                "KERNELSU_BASE_COMMIT": {"old": "2" * 40, "new": "2" * 40, "relation": "unchanged"},
                "SUSFS_COMMIT": {"old": "3" * 40, "new": "b" * 40, "relation": "forward"},
                "KERNEL_PATCHES_COMMIT": {"old": "4" * 40, "new": "c" * 40, "relation": "unchanged"},
                "ANYKERNEL_COMMIT": {"old": "5" * 40, "new": "d" * 40, "relation": "forward"},
                "BASEBAND_GUARD_COMMIT": {"old": "6" * 40, "new": "e" * 40, "relation": "forward"},
                "DROIDSPACES_COMMIT": {"old": "7" * 40, "new": "f" * 40, "relation": "forward"},
            },
            "changes_detected": True,
            "kernelsu": {
                "expected_version": 33234,
                "merge_base": "2" * 40,
                "current_tag": "v3.3.0",
                "current_tag_object": "d" * 40,
                "current_tag_commit": "d" * 40,
                "version_tag": "v3.3.0",
                "version_tag_commit": "d" * 40,
                "version_tag_object": "d" * 40,
            },
            "selected_source": selected_source,
            "resolved_manifest": resolved_manifest,
        }
        for constant, item in plan["components"].items():
            metadata = tool.COMPONENTS[constant]
            item.update(
                {
                    "name": metadata["name"],
                    "url": metadata["url"],
                    "ref": metadata["ref"],
                    "old_tree": item["old"],
                    "new_tree": item["new"],
                    "new_subject": "reviewed forward update",
                    "changed_paths": [] if item["old"] == item["new"] else ["M\treviewed-path"],
                    "forward_commit_count": 0 if item["old"] == item["new"] else 1,
                }
            )
            item["relation"] = "unchanged" if item["old"] == item["new"] else "forward"
        changed = tool.apply_plan(
            build, validator, report, approval, plan
        )
        self.assertTrue(changed)
        text = build.read_text()
        self.assertIn('KERNELSU_COMMIT="' + '1' * 40 + '"', text)
        self.assertIn('KERNELSU_BASE_COMMIT="' + '2' * 40 + '"', text)
        self.assertIn('EXPECTED_KERNELSU_VERSION="33234"', text)
        self.assertIn('KERNELSU_TAG="v3.3.0"', text)
        self.assertIn('KERNELSU_TAG_OBJECT="' + 'd' * 40 + '"', text)
        self.assertIn('KERNELSU_TAG_COMMIT="' + 'd' * 40 + '"', text)
        pending = (
            "5.10.266-lts-head-8888888-experimental-zyc-clang17-fulllto-"
            f"{tool.nomount_contract.pending_identity_label(tool.plan_nomount_identity(plan))}"
        )
        self.assertIn(f'CONFIG_HASH_CALIBRATION_SOURCE="{pending}"', text)
        self.assertEqual(text.count('="' + '0' * 64 + '"'), 3)
        self.assertEqual(json.loads(report.read_text()), plan)
        self.assertEqual(
            json.loads(approval.read_text()), tool.pending_refresh_approval(plan)
        )
        staged_hash = hashlib.sha256(build.read_bytes()).hexdigest()
        validator_text = validator.read_text()
        self.assertIn(staged_hash, validator_text)
        self.assertIn('DROIDSPACES_COMMIT="' + 'f' * 40 + '"', validator_text)
        self.assertIn('EXPECTED_KERNELSU_VERSION="33234"', validator_text)
        self.assertIn('KERNELSU_TAG="v3.3.0"', validator_text)
        self.assertIn('KERNELSU_TAG_OBJECT="' + 'd' * 40 + '"', validator_text)
        self.assertIn('KERNELSU_TAG_COMMIT="' + 'd' * 40 + '"', validator_text)

        result = self.work / "calibration.json"
        result.write_text(json.dumps({
            "schema_version": 1,
            "kind": "android12-gki-calibration",
            "host_contract": plan["host_contract"],
            "candidate_repository_commit": "8" * 40,
            "base_repository_commit": "7" * 40,
            "refresh_plan_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
            "forgejo_run_id": 900,
            "forgejo_run_attempt": 1,
            "freshness": {
                "pre_build": "passed",
                "post_compile": "passed",
                "pre_package": "passed",
            },
            "kernel_release": "wrong-kernel-release",
            "nomount": tool.nomount_identity(),
            **({"susfs_patches": tool.SUSFS_PATCH_IDENTITY} if "susfs_patches" in plan else {}),
            "selected_source": selected_source,
            "resolved_manifest": resolved_manifest,
            "kernelsu": {
                "version": 33234,
                "tag": "v3.3.0",
                "tag_object": "d" * 40,
                "tag_commit": "d" * 40,
            },
            "toolchain": {
                "name": "zyc-clang-17.0.0-20230725",
                "version": (
                    "ZyC clang version 17.0.0 (https://github.com/llvm/llvm-project "
                    "c669541c969c70190933b4a16384c60de80242c0)"
                ),
            },
            "hashes": {
                "normal_image_sha256": "1a" * 32,
                "normalized_config_sha256": "3c" * 32,
            },
            "terminal_reason": "calibration-sentinel",
            "publishable": False,
        }) + "\n")
        freeze_kwargs = dict(
            plan_path=report,
            approval_path=approval,
            approving_actor="ivan",
            repository_commit="8" * 40,
            run_id="900",
            run_attempt="1",
            expected_plan_sha256=hashlib.sha256(report.read_bytes()).hexdigest(),
        )
        with self.assertRaises(tool.RefreshError):
            tool.freeze_calibration(
                build, validator, result,
                "forgejo-refresh-run-900-commit-" + "8" * 40,
                **freeze_kwargs,
            )
        result_data = json.loads(result.read_text())
        result_data["kernel_release"] = "5.10.266-android12-Wild"
        result_data["toolchain"]["version"] = "wrong clang"
        result.write_text(json.dumps(result_data) + "\n")
        with self.assertRaises(tool.RefreshError):
            tool.freeze_calibration(
                build, validator, result,
                "forgejo-refresh-run-900-commit-" + "8" * 40,
                **freeze_kwargs,
            )
        result_data["toolchain"]["version"] = (
            "ZyC clang version 17.0.0 (https://github.com/llvm/llvm-project "
            "c669541c969c70190933b4a16384c60de80242c0)"
        )
        result.write_text(json.dumps(result_data) + "\n")
        tool.freeze_calibration(
            build,
            validator,
            result,
            "forgejo-refresh-run-900-commit-" + "8" * 40,
            **freeze_kwargs,
        )
        frozen = build.read_text()
        self.assertIn('CONFIG_HASH_CALIBRATION_SOURCE="forgejo-refresh-run-900-commit-' + '8' * 40 + '"', frozen)
        self.assertIn('EXPECTED_NORMAL_IMAGE_SHA256="' + '1a' * 32 + '"', frozen)
        self.assertIn('EXPECTED_NORMALIZED_CONFIG_SHA256="' + '3c' * 32 + '"', frozen)
        for name in (
            "EXPECTED_NORMAL_IMAGE_SHA256",
            "EXPECTED_NORMALIZED_CONFIG_SHA256",
        ):
            self.assertNotIn(f'{name}="' + '0' * 64 + '"', frozen)
        frozen_hash = hashlib.sha256(build.read_bytes()).hexdigest()
        self.assertIn(frozen_hash, validator.read_text())
        self.assertIn(hashlib.sha256(result.read_bytes()).hexdigest(), validator.read_text())
        self.assertEqual(
            json.loads(approval.read_text()),
            {
                "schema_version": 1,
                "approving_actor": "ivan",
                "forgejo_run_attempt": 1,
                "forgejo_run_id": 900,
                "candidate_parent_commit": "7" * 40,
                "candidate_repository_commit": "8" * 40,
                "refresh_plan_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
                "calibration_sha256": hashlib.sha256(result.read_bytes()).hexdigest(),
                "nomount": tool.nomount_identity(),
                "selected_source": selected_source,
                "resolved_manifest": resolved_manifest,
            },
        )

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
        forward["susfs_patches"] = tool.SUSFS_PATCH_IDENTITY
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
        equivalent_tree["susfs_patches"] = tool.SUSFS_PATCH_IDENTITY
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
        tool = load_tool()
        build = BUILD_SCRIPT.read_text()
        tracked = source_transition_plan(tool, build, None, modern=True)
        # Synthetic paired-forward evidence, independent of the moving live count.
        for count in (1, 5, 9):
            with self.subTest(base_forward_commit_count=count):
                plan = deepcopy(tracked)
                plan["susfs_patches"] = tool.SUSFS_PATCH_IDENTITY
                item = {key: "a" * 40 for key in tool.PAIRED_KERNELSU_EVIDENCE_KEYS}
                item.update(
                    tool.COMPONENTS["KERNELSU_COMMIT"],
                    old="1" * 40, new="2" * 40,
                    relation=tool.PAIRED_KERNELSU_FORWARD_RELATION,
                    old_tree="3" * 40, new_tree="4" * 40,
                    old_base="5" * 40, new_base="6" * 40,
                    old_base_tree="7" * 40, new_base_tree="8" * 40,
                    old_integration_merge_base="5" * 40,
                    new_integration_merge_base="6" * 40,
                    base_merge_base="5" * 40,
                    old_official_sync_commit="5" * 40,
                    new_official_sync_commit="6" * 40,
                    official_sync_repository=tool.KERNELSU_OFFICIAL_SYNC_FIXED["repository"],
                    official_sync_ref="refs/heads/dev",
                    official_sync_remote_head="6" * 40,
                    forward_commit_count=count + 1,
                    reverse_commit_count=1,
                    base_forward_commit_count=count,
                    base_forward_commits=[f"{i:040x}" for i in range(1, count)] + ["6" * 40],
                    new_subject="synthetic integration",
                )
                item["base_forward_commits_sha256"] = tool.sha256_lines(item["base_forward_commits"])
                for key in ("changed_paths", "base_changed_paths", "integrated_kernel_changed_paths", "base_kernel_changed_paths"):
                    item[key] = ["M\tkernel/synthetic.c"]
                for side in ("old", "new"):
                    for noun, singular, values in (
                        ("commits", "commit", [item[side]]),
                        ("subjects", "subject", ["synthetic integration"]),
                        ("patch_ids", "patch_id", ["9" * 40]),
                    ):
                        key = f"{side}_integration_{noun}"
                        item[key] = values
                        item[f"{key}_sha256"] = tool.sha256_lines(values)
                        item[f"{side}_integration_{singular}_count"] = len(values)
                item["integration_series_comparison"] = tool.integration_series_comparison(
                    item["old_integration_subjects"], item["new_integration_subjects"],
                    item["old_integration_patch_ids"], item["new_integration_patch_ids"],
                )
                plan["components"]["KERNELSU_COMMIT"] = item
                plan["components"]["KERNELSU_BASE_COMMIT"] = {
                    **tool.COMPONENTS["KERNELSU_BASE_COMMIT"],
                    "old": item["old_base"], "new": item["new_base"],
                    "old_tree": item["old_base_tree"], "new_tree": item["new_base_tree"],
                    "relation": "forward", "new_subject": "synthetic base",
                    "changed_paths": item["base_changed_paths"], "forward_commit_count": count,
                }
                plan["kernelsu"] = {
                    key: tracked["kernelsu"][key]
                    for key in ("current_tag", "current_tag_object", "current_tag_commit",
                                "version_tag", "version_tag_object", "version_tag_commit", "expected_version")
                }
                plan["kernelsu"].update(
                    {key: item[key] for key in tool.PAIRED_KERNELSU_EVIDENCE_KEYS},
                    merge_base=item["new_base"],
                )
                plan["changes_detected"] = plan["calibration_required"] = True
                candidate_build = build
                for name in ("KERNELSU_COMMIT", "KERNELSU_BASE_COMMIT"):
                    candidate_build = tool.replace_assignment(
                        candidate_build, name, tool.one_assignment(build, name),
                        plan["components"][name]["new"],
                    )
                candidate_build = pending_build_text(tool, candidate_build)
                plan["nomount"] = tool.nomount_identity()
                if plan["schema_version"] == 2:
                    plan["nomount_transition"] = {"old": plan["nomount"], "new": plan["nomount"], "audit": None}
                # This fixture changes the consumed tuple; bind its proof anew.
                # Always exercise the modern evidence, including on legacy main.
                plan[tool.official_freshness.FIELD] = freshness_fixture.reprove(plan)
                self.assert_kernelsu_relation_evidence_is_fail_closed(
                    tool, plan, candidate_build
                )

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
        tool = load_tool()
        self.assertTrue(hasattr(tool, "paired_forward_kernelsu_relation"))
        self.assertTrue(hasattr(tool, "verify_official_kernelsu_base"))
        self.assertFalse(
            hasattr(tool, "retain_kernelsu_pins_if_semantically_current")
        )

        repository = self.work / "integration-only-kernelsu"
        repository.mkdir()

        def git(*args):
            return subprocess.run(
                ["git", "-C", str(repository), *args], check=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ).stdout.strip()

        def write(relative, content):
            path = repository / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

        def commit(subject):
            git("add", ".")
            git("commit", "-q", "-m", subject)
            return git("rev-parse", "HEAD")

        git("init", "-q")
        git("config", "user.name", "Refresh Test")
        git("config", "user.email", "refresh@example.invalid")
        write("kernel/base.c", "unchanged official base\n")
        base = commit("official base")
        write("kernel/common.c", "common integration\n")
        common_integration = commit("common integration")
        write("kernel/integration.c", "old integration\n")
        old_integration = commit("old integration")
        write("kernel/integration-forward.c", "new integration\n")
        new_integration = commit("integration only forward")

        relation, evidence = tool.paired_forward_kernelsu_relation(
            repository / ".git", old_integration, new_integration, base, base,
        )
        self.assertEqual(relation, "integration-only-forward")
        self.assertEqual(evidence["old_base"], base)
        self.assertEqual(evidence["new_base"], base)
        self.assertEqual(evidence["base_forward_commits"], [])
        self.assertEqual(evidence["base_forward_commit_count"], 0)
        self.assertEqual(evidence["forward_commit_count"], 1)
        self.assertEqual(evidence["reverse_commit_count"], 0)
        self.assertEqual(evidence["integration_forward_merge_base"], old_integration)
        self.assertEqual(
            evidence["new_integration_commits"][:-1],
            evidence["old_integration_commits"],
        )
        self.assertEqual(
            evidence["new_integration_patch_ids"][:-1],
            evidence["old_integration_patch_ids"],
        )

        git("switch", "-q", "-c", "equivalent-rewrite", common_integration)
        write("kernel/integration.c", "old integration\n")
        git("add", ".")
        rewrite_environment = {
            **os.environ,
            "GIT_AUTHOR_DATE": "2001-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z",
        }
        subprocess.run(
            ["git", "-C", str(repository), "commit", "-q", "-m", "old integration"],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=rewrite_environment,
        )
        equivalent_rewrite = git("rev-parse", "HEAD")
        relation, rewrite_evidence = tool.paired_forward_kernelsu_relation(
            repository / ".git", old_integration, equivalent_rewrite, base, base,
        )
        self.assertEqual(relation, "integration-only-equivalent-tree")
        self.assertEqual(rewrite_evidence["rewrite_merge_base"], common_integration)
        self.assertEqual(rewrite_evidence["old_tree"], rewrite_evidence["new_tree"])
        self.assertEqual(
            rewrite_evidence["old_integrated_kernel_tree"],
            rewrite_evidence["new_integrated_kernel_tree"],
        )
        self.assertEqual(rewrite_evidence["changed_paths"], [])
        self.assertEqual(rewrite_evidence["integrated_kernel_changed_paths"], [])
        self.assertEqual(
            rewrite_evidence["old_integration_subjects"],
            rewrite_evidence["new_integration_subjects"],
        )
        self.assertEqual(
            rewrite_evidence["old_integration_patch_ids"],
            rewrite_evidence["new_integration_patch_ids"],
        )
        self.assertEqual(rewrite_evidence["forward_commit_count"], 1)
        self.assertEqual(rewrite_evidence["reverse_commit_count"], 1)

        old_subjects = ["kernel: susfs (v2.2.0): Introduce SuSFS"] + [
            f"unchanged integration {index}" for index in range(1, 13)
        ]
        new_subjects = ["kernel: susfs (v2.3.0): Introduce SuSFS"] + old_subjects[1:]
        self.assertTrue(tool.integration_subjects_equivalent(old_subjects, new_subjects))
        self.assertTrue(tool.integration_rewrite_subjects_allowed(
            old_subjects, new_subjects, full_series_rewrite=True
        ))
        self.assertFalse(tool.integration_rewrite_subjects_allowed(
            old_subjects, new_subjects, full_series_rewrite=False
        ))
        self.assertFalse(tool.integration_subjects_equivalent(old_subjects[:1], new_subjects[:1]))
        rejected_subjects = ["kernel: susfs (v9.9.9): unreviewed rewrite"] + old_subjects[1:]
        self.assertFalse(tool.integration_subjects_equivalent(old_subjects, rejected_subjects))

        git("switch", "-q", "-c", "rejected-subject-rewrite", common_integration)
        write("kernel/integration.c", "old integration\n")
        rejected_subject = commit("kernel: susfs (v9.9.9): unreviewed rewrite")
        with self.assertRaisesRegex(tool.RefreshError, "strict forward"):
            tool.paired_forward_kernelsu_relation(
                repository / ".git", old_integration, rejected_subject, base, base,
            )

        with self.assertRaisesRegex(tool.RefreshError, "strict forward"):
            tool.paired_forward_kernelsu_relation(
                repository / ".git", new_integration, old_integration, base, base,
            )
        with self.assertRaisesRegex(tool.RefreshError, "one-sided KernelSU tuple"):
            tool.paired_forward_kernelsu_relation(
                repository / ".git", old_integration, old_integration,
                base, new_integration,
            )
        build = BUILD_SCRIPT.read_text()
        self.assertNotIn("kernelsu_semantic_freshness.py", build)
        self.assertIn(
            "KernelSU refs moved; run the component refresh workflow", build
        )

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
