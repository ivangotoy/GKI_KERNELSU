"""Synthetic identity evidence for lifecycle tests; never live freshness evidence.

Real remote/fetch, ancestry, tree and tag behavior is exercised separately by
 test_kernelsu_official_freshness with real Git repositories and task live probes.
"""
from unittest import mock
from copy import deepcopy
import pathlib
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
from tools import kernelsu_official_freshness as proof
def evidence(integration, base, identity, *, observed_fork_dev_head=None,
             observed_official_head=None, legacy=False):
    kernel = {"tree": "1" * 40, "entries_sha256": "2" * 64, "resolved_links": {},
              "kernel/setup.sh": "100755 blob " + "3" * 40 + "\tkernel/setup.sh",
              "kernel/Kbuild": "100644 blob " + "4" * 40 + "\tkernel/Kbuild"}
    result = {"schema_version": 2 if legacy else 3, "official_repository": proof.OFFICIAL,
            "official_ref": "refs/heads/dev", "fork_repository": proof.FORK,
            "integration_ref": "refs/heads/dev-susfs", "base_ref": "refs/heads/dev",
            "integration": integration, "sync_commit": base, "observed_official_head": base,
            "official_forward_count": 0, "consumed_official_kernel": dict(kernel),
            "consumed_integration_kernel": dict(kernel), "identity": dict(identity)}
    if not legacy:
        result["observed_fork_dev_head"] = observed_fork_dev_head or base
    if observed_official_head is not None:
        result["observed_official_head"] = observed_official_head
        result["official_forward_count"] = 0 if observed_official_head == base else 2
    return result


def reprove(plan):
    return evidence(*proof.plan_tuple(plan))


def calibration_phases(plan):
    """Carry the reviewed consumed inputs into each synthetic calibration phase.

    Mocking the remote probe does not supply persisted evidence. Keep the exact
    recorded proof (including observed advances and resolved symlink inputs).
    Legacy plans explicitly retain their pre-attestation shape.
    """
    if proof.FIELD not in plan:
        return {}
    proof.validate_plan(plan)
    return {proof.FIELD: {phase: deepcopy(plan[proof.FIELD])
                         for phase in ('pre_build', 'post_compile', 'pre_package')}}


def remote(integration, base, expected, recorded=None, **kwargs):
    return evidence(integration, base, expected)


class SyntheticFreshnessMixin:
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(proof, "verify_remote", side_effect=remote)
        self.freshness_probe = patch.start()
        self.addCleanup(patch.stop)
