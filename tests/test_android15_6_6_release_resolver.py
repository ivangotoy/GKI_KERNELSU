#!/usr/bin/env python3
import importlib.util
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "android15_6_6_release_resolver",
    ROOT / "tools/android15_6_6_release_resolver.py",
)
if SPEC is None or SPEC.loader is None:
    raise AssertionError("Android15 release resolver is not importable")
RESOLVER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RESOLVER)

BRANCH_REF = "refs/heads/android15-6.6-lts"
HEAD = "0380f96e36da2491a299b5429a6bda378c69e09e"
PAYLOAD = f"{HEAD}\t{BRANCH_REF}\n"


class Android1566ReleaseResolverTest(unittest.TestCase):
    def test_accepts_one_exact_bounded_branch_head(self):
        RESOLVER.assert_exact_branch_head(PAYLOAD, BRANCH_REF, HEAD)
        self.assertEqual(
            RESOLVER.parse_exact_branch_head(PAYLOAD, BRANCH_REF), HEAD,
        )

    def test_rejects_branch_head_movement(self):
        with self.assertRaises(SystemExit):
            RESOLVER.assert_exact_branch_head(
                PAYLOAD.replace(HEAD, "1" * 40), BRANCH_REF, HEAD,
            )

    def test_rejects_absent_duplicate_unbounded_and_malformed_responses(self):
        values = (
            "",
            PAYLOAD + PAYLOAD,
            PAYLOAD + f"{'2' * 40}\trefs/heads/android15-6.6\n",
            PAYLOAD.replace(HEAD, "not-a-sha"),
            PAYLOAD.replace(BRANCH_REF, "refs/tags/android15-6.6.142_r00"),
        )
        for payload in values:
            with self.subTest(payload=payload), self.assertRaises(SystemExit):
                RESOLVER.assert_exact_branch_head(payload, BRANCH_REF, HEAD)

    def test_rejects_tag_short_or_other_expected_refs_and_bad_hash(self):
        for ref in (
            "refs/tags/android15-6.6.142_r00",
            "android15-6.6-lts",
            "refs/heads/android15-6.6",
        ):
            with self.subTest(ref=ref), self.assertRaises(SystemExit):
                RESOLVER.assert_exact_branch_head(PAYLOAD, ref, HEAD)
        with self.assertRaises(SystemExit):
            RESOLVER.assert_exact_branch_head(PAYLOAD, BRANCH_REF, "bad")


if __name__ == "__main__":
    unittest.main()
