"""Optional resource limits, independent of upstream document groups."""
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import unittest
from unittest import mock

from tests import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "limits_inventory_fixture", ROOT / "tests/test_compiled_config_inventory.py"
)
fixture = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fixture)
LIMITS = (
    "CONFIG_CGROUPS", "CONFIG_CGROUP_SCHED", "CONFIG_FAIR_GROUP_SCHED",
    "CONFIG_CFS_BANDWIDTH", "CONFIG_CGROUP_PIDS",
)


class DroidspacesLimitsTests(unittest.TestCase):
    def setUp(self):
        self.harness = fixture.CompiledConfigInventoryTests()
        self.harness.setUpClass()
        self.addCleanup(self.harness.tearDownClass)

    def test_actual_request_blocks_disable_limits_and_enable_dependencies(self):
        common = fixture.WORK / "common"
        config = common / "arch/arm64/configs/gki_defconfig"
        config.parent.mkdir(parents=True)
        for script in ("build-gki-5.10.sh", "build-gki-6.6.sh"):
            source = (ROOT / script).read_text()
            setter = re.search(r"^set_config\(\) \{\n.*?^\}", source, re.M | re.S).group()
            block = source.split(
                ("# User-requested DroidSpaces" if script == "build-gki-5.10.sh" else "# DroidSpaces")
                + " optional CPU/process limits (not upstream requirements).\n", 1
            )[1]
            if script == "build-gki-5.10.sh":
                helper = re.search(r"^apply_config_list\(\) \{\n.*?^\}", source, re.M | re.S).group()
                block = block.split("\nCONFIGS", 1)[0] + "\nCONFIGS\n"
            else:
                helper = ""
                block = block.split("\n# NTSync", 1)[0]
            for initial in ("", "CONFIG_CFS_BANDWIDTH=m\n# CONFIG_CGROUP_PIDS is not set\n", "CONFIG_CFS_BANDWIDTH=y\nCONFIG_CGROUP_PIDS=y\n"):
                with self.subTest(script=script, initial=initial):
                    config.write_text(initial)
                    subprocess.run(
                        ["bash", "-euc", 'require_file() { test -f "$1"; }\n'
                         'die() { echo "$*" >&2; exit 1; }\n'
                         + setter + "\n" + helper + "\n" + block],
                        env=dict(os.environ, COMMON_DIR=str(common)),
                        check=True, capture_output=True, text=True, timeout=10,
                    )
                    self.assertEqual(
                        fixture.inventory_tool.parse_symbols(config.read_text()),
                        {symbol: ("n" if symbol in ("CONFIG_CFS_BANDWIDTH", "CONFIG_CGROUP_PIDS") else "y") for symbol in LIMITS},
                    )

    def test_both_inventory_paths_report_limits_separately(self):
        for check in (
            self.harness.test_image_emits_human_readable_selected_symbols,
            self.harness.test_target_contract_is_y_in_image_and_inventory_is_identity_bound,
        ):
            with self.subTest(check=check.__name__):
                self.harness.setUp()
                check()
                inventory = json.loads((fixture.WORK / "inventory.json").read_text())
                expected = {s: "y" for s in LIMITS}
                expected.update(CONFIG_CFS_BANDWIDTH="n", CONFIG_CGROUP_PIDS="n")
                self.assertEqual(inventory["droidspaces_requested_limits"], expected)
                for symbol in LIMITS:
                    self.assertEqual(inventory["selected_symbols"][symbol], expected[symbol])
                    self.assertNotIn(symbol, inventory["wild_full_contract"]["required_builtin_symbols"])

    def test_both_inventory_paths_reject_each_missing_disabled_or_modular_limit(self):
        self.harness.setUp()
        target = json.loads(self.harness.target_path.read_text())
        source = self.harness.source_tree(target)
        image, output = fixture.WORK / "Image", fixture.WORK / "inventory.json"
        for targeted in (False, True):
            for symbol in LIMITS:
                invalid = ("absent", "y", "m") if symbol in ("CONFIG_CFS_BANDWIDTH", "CONFIG_CGROUP_PIDS") else ("absent", "n", "m")
                for value in invalid:
                    with self.subTest(targeted=targeted, symbol=symbol, value=value):
                        config = fixture.wild_full_config({symbol}, targeted=targeted)
                        if value == "n":
                            config += f"# {symbol} is not set\n"
                        elif value in ("y", "m"):
                            config += f"{symbol}={value}\n"
                        image.write_bytes(fixture.image_with_config(
                            config,
                            workspace=self.harness.workspace if targeted else ROOT,
                            family="android15" if targeted else "android12",
                        ))
                        if targeted:
                            result = self.harness.invoke_target(image, output, "a" * 40, source)
                            error = result.stderr
                            self.assertNotEqual(result.returncode, 0)
                        else:
                            with mock.patch.object(fixture.sys, "argv", [str(fixture.TOOL), str(image), str(output)]):
                                with self.assertRaises(SystemExit) as raised:
                                    fixture.inventory_tool.main()
                            error = str(raised.exception)
                        self.assertIn("DroidSpaces optional limit config", error)
                        self.assertIn(f"{symbol}={value}", error)
                        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
