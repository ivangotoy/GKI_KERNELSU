#!/usr/bin/env python3
import unittest

from tools.android12_release_resolver import (
    assert_exact_branch_head,
    parse_exact_branch_head,
)


BRANCH_REF = "refs/heads/android12-5.10-lts"
SELECTED_HEAD = "8059ae219630120955ce6281668ffa709fd87521"


class Android12ReleaseResolverTest(unittest.TestCase):
    def test_accepts_exact_bounded_branch_response(self):
        payload = f"{SELECTED_HEAD}\t{BRANCH_REF}\n"
        self.assertEqual(parse_exact_branch_head(payload, BRANCH_REF), SELECTED_HEAD)
        assert_exact_branch_head(payload, BRANCH_REF, SELECTED_HEAD)

    def test_rejects_advanced_selected_branch(self):
        payload = f"{'1' * 40}\t{BRANCH_REF}\n"
        with self.assertRaisesRegex(SystemExit, "advanced or changed"):
            assert_exact_branch_head(payload, BRANCH_REF, SELECTED_HEAD)

    def test_rejects_broad_or_ambiguous_response(self):
        payload = (
            f"{SELECTED_HEAD}\t{BRANCH_REF}\n"
            f"{'2' * 40}\trefs/heads/android12-5.10\n"
        )
        with self.assertRaisesRegex(SystemExit, "absent or ambiguous"):
            parse_exact_branch_head(payload, BRANCH_REF)

    def test_rejects_wrong_or_malformed_ref_and_head(self):
        with self.assertRaisesRegex(SystemExit, "malformed live LTS branch ref"):
            parse_exact_branch_head(
                f"{SELECTED_HEAD}\trefs/heads/android12-5.10\n",
                "refs/heads/android12-5.10",
            )
        with self.assertRaisesRegex(SystemExit, "out-of-bounds"):
            parse_exact_branch_head(f"not-a-sha\t{BRANCH_REF}\n", BRANCH_REF)
        with self.assertRaisesRegex(SystemExit, "malformed expected"):
            assert_exact_branch_head(
                f"{SELECTED_HEAD}\t{BRANCH_REF}\n", BRANCH_REF, "not-a-sha"
            )


if __name__ == "__main__":
    unittest.main()
