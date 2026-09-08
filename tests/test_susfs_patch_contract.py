import copy
import importlib.util
import pathlib
import tempfile
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))


class SusfsPatchContractTest(unittest.TestCase):
    def test_open_redirect_is_required_with_nomount(self):
        spec = importlib.util.spec_from_file_location("inventory", ROOT / "tools/compiled-config-inventory.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertIn("CONFIG_KSU_SUSFS_OPEN_REDIRECT", module.WILD_FULL_BUILTIN_SYMBOLS)
        self.assertNotIn("CONFIG_KSU_SUSFS_OPEN_REDIRECT", module.WILD_FULL_DISABLED_SYMBOLS)

    def test_immutable_patch_identity_rejects_commit_order_and_blob_changes(self):
        from tools import susfs_patch_contract as tool
        contract = tool.load_contract(ROOT)
        for mutation in ("commit", "order", "blob", "scope"):
            bad = copy.deepcopy(contract)
            if mutation == "commit":
                bad["patches"][0]["commit"] = "0" * 40
            elif mutation == "order":
                bad["patches"].reverse()
            elif mutation == "blob":
                bad["patches"][0]["sha256"] = "0" * 64
            else:
                bad["patches"][0]["path"] = "../outside.patch"
            with self.subTest(mutation=mutation), self.assertRaises(tool.ContractError):
                tool.validate_contract(bad, ROOT)

    def test_live_source_drift_fails_closed(self):
        from tools import susfs_patch_contract as tool
        contract = tool.load_contract(ROOT)
        tool.assert_live(contract, contract["commit"])
        with self.assertRaisesRegex(tool.ContractError, "moved"):
            tool.assert_live(contract, "0" * 40)

    def test_patch_file_tampering_fails_before_source_mutation(self):
        from tools import susfs_patch_contract as tool
        contract = tool.load_contract(ROOT)
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for item in contract["patches"]:
                path = root / item["path"]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes((ROOT / item["path"]).read_bytes() + b"tampered\n")
            with self.assertRaisesRegex(tool.ContractError, "SHA-256"):
                tool.validate_contract(contract, root)


if __name__ == "__main__":
    unittest.main()
