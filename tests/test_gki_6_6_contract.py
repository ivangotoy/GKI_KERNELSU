#!/usr/bin/env python3
import copy
import hashlib
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
TARGET = ROOT / ".github/config/android15-6.6.json"
TOOL = ROOT / "tools/gki_6_6_contract.py"
WORK = pathlib.Path(os.environ.get("TMPDIR", ROOT / "tests")) / f".gki-6.6-contract-test-{os.getpid()}"

from tools import gki_6_6_contract as contract_tool

DOCUMENT_FIXTURE = json.loads((ROOT / 'tests/fixtures/droidspaces-kernel-configuration.json').read_text())
CURRENT_DOCUMENT = DOCUMENT_FIXTURE['current_document_ff39a376']


class WildIdentityTests(unittest.TestCase):
    def test_patch_month_and_custom_lts_fallback(self):
        from datetime import datetime, timezone
        now = datetime(2026, 9, 30, 23, 59, tzinfo=timezone.utc)
        epoch = int(datetime(2026, 9, 5, 4, 20, tzinfo=timezone.utc).timestamp())
        data = json.loads(TARGET.read_text())
        self.assertEqual(contract_tool.wild_build_epoch(data, now), epoch)
        self.assertEqual(contract_tool.wild_build_epoch({**data, "os_patch_level": "2025-10"}, now),
                         1759638000)
        for month in ("2026-13", "2026-9", "2026-09-29", "custom"):
            with self.subTest(month=month), self.assertRaises(contract_tool.ContractError):
                contract_tool.wild_build_epoch({**data, "os_patch_level": month}, now)
        identity = contract_tool.observed_build_identity(data, data["build_identity"]["kernel_release"], epoch, "a" * 40)
        contract_tool.validate_observed_build_identity(data, identity)
        contract_tool.verify_build_timestamp("banner Sat Sep  5 04:20:00 UTC 2026", epoch)
        for release, stamp in (("6.6.144-android15-8-gbbbbbbbbbbbb-4k", epoch),
                               (data["build_identity"]["kernel_release"], data["source_date_epoch"]),
                               (data["build_identity"]["kernel_release"], 1776300934)):
            with self.subTest(release=release, stamp=stamp), self.assertRaises(contract_tool.ContractError):
                contract_tool.observed_build_identity(data, release, stamp, "a" * 40)
        with self.assertRaises(contract_tool.ContractError):
            contract_tool.verify_build_timestamp("banner Thu Apr 16 00:00:00 UTC 2026", epoch)

    def test_kleaf_timestamp_producer_and_strict_validation(self):
        # kernel/build f71dbd37ecb1a45fadbcce80d1beeb5fb1833166:
        # _setup_env.sh overwrites the caller's timestamp with `date -d @epoch`
        # under C/UTC. Its pinned Toybox date uses a space-padded day.
        # common 712c2cd5cdc1c35470b3142e46622c0a8decc7c4 init/Makefile
        # preserves that quoted timestamp in UTS_VERSION (not compile.h).
        producer = '''
export TZ=UTC
export LC_ALL=C
export KBUILD_BUILD_TIMESTAMP="$(date -d @${SOURCE_DATE_EPOCH})"
utsver=$(echo '#1' SMP PREEMPT "$KBUILD_BUILD_TIMESTAMP" | cut -b -64)
printf '%s' "$utsver"
'''
        data = json.loads(TARGET.read_text())
        release = data['build_identity']['kernel_release']
        for month, expected in (
                ('2026-10', 'Mon Oct  5 04:20:00 UTC 2026'),
                ('2026-11', 'Thu Nov  5 04:20:00 UTC 2026'),
                ('2025-10', 'Sun Oct  5 04:20:00 UTC 2025')):
            with self.subTest(month=month):
                epoch = contract_tool.wild_build_epoch({'os_patch_level': month})
                uts = subprocess.check_output(['sh', '-ec', producer], text=True,
                    env={**os.environ, 'SOURCE_DATE_EPOCH': str(epoch),
                         'TZ': 'Pacific/Honolulu', 'LC_ALL': 'C',
                         'KBUILD_BUILD_TIMESTAMP': 'caller timestamp is overwritten'})
                self.assertEqual(uts, '#1 SMP PREEMPT ' + expected)
                banner = release + ' (compiler) ' + uts
                contract_tool.verify_build_timestamp(banner, epoch)
                contract_tool.observed_build_identity(data, release, epoch, 'a' * 40)
                for old, new in (('  5 ', ' 05 '), ('  5 ', '  6 '),
                                 ('04:20:00', '05:20:00'), ('04:20:00', '04:21:00'),
                                 ('04:20:00', '04:20:01'), ('UTC', 'GMT'),
                                 (expected[4:7], 'Dec'), (expected[:3], 'Tue'),
                                 (expected[-4:], '2027')):
                    with self.subTest(tampering=(old, new)), self.assertRaises(
                            contract_tool.ContractError):
                        contract_tool.verify_build_timestamp(banner.replace(old, new), epoch)
                for shift in (-1, 1, 3600, 86400):
                    with self.subTest(shift=shift):
                        with self.assertRaises(contract_tool.ContractError):
                            contract_tool.verify_build_timestamp(banner, epoch + shift)
                        with self.assertRaises(contract_tool.ContractError):
                            contract_tool.observed_build_identity(data, release, epoch + shift, 'a' * 40)
                with self.assertRaises(contract_tool.ContractError):
                    contract_tool.observed_build_identity(data, release + '-changed', epoch, 'a' * 40)

    def test_compiled_page_size_and_localversion_are_verified(self):
        data = json.loads(TARGET.read_text())
        symbols = {'CONFIG_LOCALVERSION': '"-4k"', 'CONFIG_ARM64_4K_PAGES': 'y'}
        contract_tool.verify_release_config(data, symbols)
        for key, value in (('CONFIG_LOCALVERSION', '""'), ('CONFIG_ARM64_4K_PAGES', 'n'),
                           ('CONFIG_ARM64_16K_PAGES', 'y'), ('CONFIG_ARM64_64K_PAGES', 'y')):
            with self.subTest(key=key), self.assertRaises(contract_tool.ContractError):
                contract_tool.verify_release_config(data, {**symbols, key: value})


class PreparedSourceIntegrityTests(unittest.TestCase):
    def test_prepared_source_checks_version_kmi_and_clean_head(self):
        data = json.loads(TARGET.read_text())
        import tempfile
        with tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"]) as directory:
            common = pathlib.Path(directory)
            makefile = f"VERSION = 6\nPATCHLEVEL = 6\nSUBLEVEL = {data['sublevel']}\nEXTRAVERSION =\n"
            config = 'BRANCH=android15-6.6\nKMI_GENERATION=8\n'
            (common / 'Makefile').write_text(makefile)
            (common / 'build.config.common').write_text(config)
            with mock.patch.object(contract_tool.subprocess, 'check_output', side_effect=['b'*40, '']):
                self.assertEqual(contract_tool.prepared_common_head(data, common), 'b'*40)
            for path, changed in (('Makefile', makefile.replace('VERSION = 6', 'VERSION = 5')),
                                  ('Makefile', makefile.replace(f"SUBLEVEL = {data['sublevel']}", 'SUBLEVEL = 0')),
                                  ('Makefile', makefile.replace('EXTRAVERSION =', 'EXTRAVERSION = -custom')),
                                  ('build.config.common', config.replace('android15', 'android14')),
                                  ('Makefile', makefile.replace('PATCHLEVEL = 6', 'PATCHLEVEL = 7')),
                                  ('build.config.common', config.replace('=8', '=9'))):
                (common / path).write_text(changed)
                with mock.patch.object(contract_tool.subprocess, 'check_output', side_effect=['b'*40, '']), \
                        self.assertRaises(contract_tool.ContractError):
                    contract_tool.prepared_common_head(data, common)
                (common / 'Makefile').write_text(makefile)
                (common / 'build.config.common').write_text(config)
            with mock.patch.object(contract_tool.subprocess, 'check_output', side_effect=['b'*40, ' M Makefile']), \
                    self.assertRaises(contract_tool.ContractError):
                contract_tool.prepared_common_head(data, common)


class DroidspacesDocumentRegressionTests(unittest.TestCase):
    def test_4344dc5f_to_6659b5b5_exact_document_transition(self):
        old = DOCUMENT_FIXTURE['current_document_4344dc5f']
        new = DOCUMENT_FIXTURE['current_document_6659b5b5']
        for fixture in (old, new):
            raw = fixture['text'].encode()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), fixture['sha256'])
            self.assertEqual(hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest(),
                             fixture['blob'])
            self.assertEqual(contract_tool.document_projection(raw),
                             contract_tool.reviewed_document_projection(contract_tool.MACVLAN_GROUPS))
        self.assertEqual(old['text'], DOCUMENT_FIXTURE['current_document_8b625e11']['text'])
        rows = [line for line in new['text'].splitlines(True) if line.startswith('| New mount API |')]
        self.assertEqual(len(rows), 1)
        self.assertEqual(new['text'].replace(rows[0], ''), old['text'])

    def test_6659b5b5_changed_and_invented_documentation_rejected(self):
        text = DOCUMENT_FIXTURE['current_document_6659b5b5']['text']
        prefix, gki = text.split('## GKI kernels (5.4 and newer)\n', 1)
        for before, after in (
                ('systemd 259 and newer', 'all systemd versions'),
                ('kernel 5.2', 'kernel 6.12'),
                ('`ProtectProc=` does nothing', '`ProtectProc=` works'),
                ('plain directory', 'secure mount'),
                ('answers EPERM', 'allows new mount calls'),
                ('LIBMOUNT_FORCE_MOUNT2=always', 'LIBMOUNT_FORCE_MOUNT2=never'),
                ('needs that variable passed along', 'needs no environment propagation'),
                ('Older systemd is left alone.', 'Older systemd requires a kernel patch.'),
                ('CONFIG_MACVLAN=y', 'CONFIG_MACVLAN=y\nCONFIG_NEW_MOUNT_API=y'),
                ('5.10 and older', '6.6 and older'),
                ('These are not optional.', 'These are optional.'),
                ('# CONFIG_CFS_BANDWIDTH=y', 'CONFIG_CFS_BANDWIDTH=y'),
                ('## What the check looks for', '## What the check looks for\n## What the check looks for')):
            self.assertIn(before, gki)
            with self.subTest(before=before), self.assertRaises(contract_tool.ContractError):
                contract_tool.document_projection((prefix + '## GKI kernels (5.4 and newer)\n' +
                                                   gki.replace(before, after, 1)).encode())
        with self.assertRaises(contract_tool.ContractError):
            contract_tool.document_projection((text + '\nGKI 6.6 requires an invented mount patch.\n').encode())

    def test_current_746a9e1e_exact_projection(self):
        fixture = DOCUMENT_FIXTURE['current_document_746a9e1e']
        raw = fixture['text'].encode()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), fixture['sha256'])
        self.assertEqual(hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest(),
                         fixture['blob'])
        self.assertEqual(contract_tool.document_projection(raw),
                         contract_tool.document_projection(DOCUMENT_FIXTURE['documents'][2]['text'].encode()))

    def test_current_746a9e1e_malformed_and_unreviewed_changes(self):
        raw = DOCUMENT_FIXTURE['current_document_746a9e1e']['text']
        prefix, gki = raw.split('## GKI kernels (5.4 and newer)\n', 1)
        changes = [
            ('## What the check looks for', ''),
            ('## What the check looks for', '## What the check looks for\n## What the check looks for'),
            ('## What the check looks for', '## Testing your kernel'),
            ('## What the check looks for', '## Where to ask'),
            ('```makefile', '~~~makefile'),
            ('```makefile', '```bash'),
            ('### Step 3: Build, flash, check', '```\n### Step 3: Build, flash, check'),
            ('### Step 3: Build, flash, check', '```bash\ntrue\n```\n### Step 3: Build, flash, check'),
            ('# --- Below configs are optional but recommended ---', ''),
            ('# --- Below configs are optional but recommended ---', '# --- Below configs are optional but recommended ---\n# --- Below configs are optional but recommended ---'),
            ('CONFIG_MACVLAN=y', 'CONFIG_MACVLAN=m'),
            ('CONFIG_MACVLAN=y', ''),
            ('CONFIG_MACVLAN=y', 'CONFIG_MACVLAN=y\nCONFIG_MACVLAN=y'),
            ('CONFIG_MACVLAN=y', 'CONFIG_MACVLAN=y\nCONFIG_FUSE_FS=y'),
            ('# CONFIG_CFS_BANDWIDTH=y', 'CONFIG_CFS_BANDWIDTH=y'),
            ('# CONFIG_CGROUP_PIDS=y', 'CONFIG_CGROUP_PIDS=y'),
            ('5.10 and older', '6.6 and older'),
            ('5.4 to 6.6', '5.4 to 6.1'),
            ('fix_sysvipc_kabi_6_7_8.patch', 'fix_sysvipc_kabi_1_2_3.patch'),
            ('./resources/kernel-patches/GKI/below-kernel-6.12/', './unreviewed/'),
            ('These are not optional.', 'These are optional.'),
            ('Do not turn on anything beyond them.', 'Enable anything else.'),
            ('Do not disable `CONFIG_MODVERSIONS`', 'Disable `CONFIG_MODVERSIONS`'),
            ('If any module is a prebuilt with no source, you cannot.', ''),
            ('probe the running kernel rather than its config', 'require all listed config options'),
            ('Hardware access is unavailable.', 'Containers cannot start.'),
            ('Without the bridge alone, NAT uses a direct veth.', ''),
            ('That limit is skipped.', 'Containers cannot start.'),
            ('Allow Sandboxing is unavailable.', 'Containers cannot start.'),
        ]
        for before, after in changes:
            with self.subTest(before=before):
                self.assertIn(before, gki)
                with self.assertRaises(contract_tool.ContractError):
                    contract_tool.document_projection((prefix + '## GKI kernels (5.4 and newer)\n' +
                                                       gki.replace(before, after, 1)).encode())
        for changed in (
                raw.replace('## Non-GKI kernels (3.18 to 4.19)', '## Configuring non-GKI kernels (legacy kernels)'),
                raw + '\n```bash\n',
                prefix + '## GKI kernels (5.4 and newer)\n' + gki.replace('CONFIG_MACVLAN=y', '').replace(
                    'CONFIG_SYSVIPC=y', 'CONFIG_SYSVIPC=y\nCONFIG_MACVLAN=y')):
            with self.assertRaises(contract_tool.ContractError):
                contract_tool.document_projection(changed.encode())

    def test_current_8b625e11_exact_projection(self):
        fixture = DOCUMENT_FIXTURE['current_document_8b625e11']
        raw = fixture['text'].encode()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), fixture['sha256'])
        self.assertEqual(hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest(),
                         fixture['blob'])
        self.assertEqual(contract_tool.document_projection(raw),
                         contract_tool.document_projection(DOCUMENT_FIXTURE['documents'][2]['text'].encode()))

    def test_current_8b625e11_malformed_and_unreviewed_changes(self):
        raw = DOCUMENT_FIXTURE['current_document_8b625e11']['text']
        prefix, gki = raw.split('## GKI kernels (5.4 and newer)\n', 1)
        changes = [
            ('without it the container can still spill into swap past its limit', 'without it containers cannot start'),
            ('A memory-limited container can still use swap.', 'Containers cannot start.'),
            ('the app greys out **Allow swap**', 'swap is always disabled by default'),
            ('CONFIG_SYSVIPC=y', 'CONFIG_SYSVIPC=m'),
            ('CONFIG_SYSVIPC=y', 'CONFIG_SYSVIPC=y\nCONFIG_MEMCG_SWAP=y'),
            ('## What the check looks for', ''),
            ('## What the check looks for', '## What the check looks for\n## What the check looks for'),
            ('## What the check looks for', '## Testing your kernel'),
            ('## What the check looks for', '## Where to ask'),
            ('```makefile', '~~~makefile'),
            ('```makefile', '```bash'),
            ('### Step 3: Build, flash, check', '```\n### Step 3: Build, flash, check'),
            ('### Step 3: Build, flash, check', '```bash\ntrue\n```\n### Step 3: Build, flash, check'),
            ('# --- Below configs are optional but recommended ---', ''),
            ('# --- Below configs are optional but recommended ---', '# --- Below configs are optional but recommended ---\n# --- Below configs are optional but recommended ---'),
            ('CONFIG_MACVLAN=y', 'CONFIG_MACVLAN=m'),
            ('CONFIG_MACVLAN=y', ''),
            ('CONFIG_MACVLAN=y', 'CONFIG_MACVLAN=y\nCONFIG_MACVLAN=y'),
            ('CONFIG_MACVLAN=y', 'CONFIG_MACVLAN=y\nCONFIG_FUSE_FS=y'),
            ('# CONFIG_CFS_BANDWIDTH=y', 'CONFIG_CFS_BANDWIDTH=y'),
            ('# CONFIG_CGROUP_PIDS=y', 'CONFIG_CGROUP_PIDS=y'),
            ('5.10 and older', '6.6 and older'),
            ('5.4 to 6.6', '5.4 to 6.1'),
            ('fix_sysvipc_kabi_6_7_8.patch', 'fix_sysvipc_kabi_1_2_3.patch'),
            ('./resources/kernel-patches/GKI/below-kernel-6.12/', './unreviewed/'),
            ('These are not optional.', 'These are optional.'),
            ('Do not turn on anything beyond them.', 'Enable anything else.'),
            ('Do not disable `CONFIG_MODVERSIONS`', 'Disable `CONFIG_MODVERSIONS`'),
            ('If any module is a prebuilt with no source, you cannot.', ''),
            ('probe the running kernel rather than its config', 'require all listed config options'),
            ('Hardware access is unavailable.', 'Containers cannot start.'),
            ('Without the bridge alone, NAT uses a direct veth.', ''),
            ('That limit is skipped.', 'Containers cannot start.'),
            ('Allow Sandboxing is unavailable.', 'Containers cannot start.'),
        ]
        for before, after in changes:
            with self.subTest(before=before):
                self.assertIn(before, gki)
                with self.assertRaises(contract_tool.ContractError):
                    contract_tool.document_projection((prefix + '## GKI kernels (5.4 and newer)\n' +
                                                       gki.replace(before, after, 1)).encode())
        for changed in (
                raw.replace('## Non-GKI kernels (3.18 to 4.19)', '## Configuring non-GKI kernels (legacy kernels)'),
                raw + '\n```bash\n',
                prefix + '## GKI kernels (5.4 and newer)\n' + gki.replace('CONFIG_MACVLAN=y', '').replace(
                    'CONFIG_SYSVIPC=y', 'CONFIG_SYSVIPC=y\nCONFIG_MACVLAN=y')):
            with self.assertRaises(contract_tool.ContractError):
                contract_tool.document_projection(changed.encode())

    def test_macvlan_exact_projection_and_optional_classification(self):
        fixture = DOCUMENT_FIXTURE["documents"][2]
        raw = fixture["text"]
        self.assertEqual(hashlib.sha256(raw.encode()).hexdigest(), fixture["sha256"])
        self.assertEqual(contract_tool.document_projection(raw.encode()),
                         contract_tool.reviewed_document_projection(contract_tool.MACVLAN_GROUPS))
        prefix, gki = raw.split("## Configuring GKI kernels", 1)
        for changed in (
                gki.replace("CONFIG_MACVLAN=y", "CONFIG_MACVLAN=m"),
                gki.replace("CONFIG_MACVLAN=y", ""),
                gki.replace("CONFIG_MACVLAN=y", "").replace("CONFIG_SYSVIPC=y", "CONFIG_SYSVIPC=y\nCONFIG_MACVLAN=y"),
                gki.replace("# CONFIG_CFS_BANDWIDTH=y", "CONFIG_CFS_BANDWIDTH=y"),
                gki.replace("# CONFIG_CGROUP_PIDS=y", "CONFIG_CGROUP_PIDS=y"),
                gki.replace("Macvlan mode unavailable.", "Macvlan is mandatory.")):
            with self.assertRaises(contract_tool.ContractError):
                contract_tool.document_projection((prefix + "## Configuring GKI kernels" + changed).encode())

    def test_nat6_exact_projection_and_rejected_partial_or_unsafe_edits(self):
        raw = DOCUMENT_FIXTURE["nat6_document_92cee270"]["text"]
        projection = contract_tool.document_projection(raw.encode())
        self.assertEqual(projection, contract_tool.reviewed_document_projection(contract_tool.NAT6_GROUPS))
        self.assertNotEqual(projection, contract_tool.reviewed_document_projection())
        prefix, gki = raw.split("## Configuring GKI kernels", 1)
        for before, after in (
            ("CONFIG_IP6_NF_NAT=y", ""),
            ("CONFIG_IP6_NF_TARGET_MASQUERADE=y", ""),
            ("CONFIG_IP6_NF_NAT=y", "CONFIG_IP6_NF_NAT=m"),
            ("# CONFIG_CFS_BANDWIDTH=y", "CONFIG_CFS_BANDWIDTH=y"),
            ("# CONFIG_CGROUP_PIDS=y", "CONFIG_CGROUP_PIDS=y"),
            ("CONFIG_USER_NS=y", "CONFIG_USER_NS=y\nCONFIG_MEMCG=y"),
            ("# IPv6 in NAT mode (NAT66)", "# Unreviewed instructions"),
        ):
            with self.subTest(before=before), self.assertRaises(contract_tool.ContractError):
                contract_tool.document_projection((prefix + "## Configuring GKI kernels" +
                    gki.replace(before, after, 1)).encode())

    def test_current_reviewed_document_preserves_frozen_projection(self):
        raw = CURRENT_DOCUMENT['text'].encode()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), CURRENT_DOCUMENT['sha256'])
        self.assertEqual(contract_tool.document_projection(raw),
                         contract_tool.document_projection(DOCUMENT_FIXTURE['documents'][1]['text'].encode()))

    def test_current_requirements_and_applicability_fail_closed(self):
        prefix, gki = CURRENT_DOCUMENT['text'].split('## Configuring GKI kernels\n', 1)
        changes = [
            ('CONFIG_SYSVIPC=y', 'CONFIG_SYSVIPC=m'),
            ('CONFIG_SYSVIPC=y', ''),
            ('CONFIG_SYSVIPC=y', 'CONFIG_SYSVIPC=y\nCONFIG_SYSVIPC=y'),
            ('CONFIG_SYSVIPC=y', 'CONFIG_SYSVIPC=y\nCONFIG_NF_TABLES=y'),
            ('# --- Below configs are optional but recommended ---', ''),
            ('CONFIG_NETFILTER_XT_MATCH_ADDRTYPE=y\n\n# --- Below configs are optional but recommended ---',
             '# --- Below configs are optional but recommended ---\nCONFIG_NETFILTER_XT_MATCH_ADDRTYPE=y'),
            ('not optional', 'optional'), ('You **must** apply', 'You may apply'),
            ('below 6.12 (', 'below 6.6 ('), ('5.10 and below only', '6.6 and below only'),
            ('fix_sysvipc_kabi_6_7_8.patch)', 'fix_sysvipc_kabi_3_4_5.patch)'),
            ('```makefile', '~~~makefile'),
            ('```makefile', '```makefile\n```\n```makefile'),
            ('## Additional resources', '### GKI requirements\nCONFIG_NEW_REQUIREMENT=y\n\n## Additional resources'),
            ('| 5.15+ | Ideal |', '| 5.15+ | Unsupported |'),
        ]
        for before, after in changes:
            self.assertIn(before, gki)
            with self.subTest(change=before), self.assertRaises(contract_tool.ContractError):
                contract_tool.document_projection((prefix + '## Configuring GKI kernels\n' + gki.replace(before, after, 1)).encode())
        for changed in (CURRENT_DOCUMENT['text'] + '\n## Configuring GKI kernels\n',
                        CURRENT_DOCUMENT['text'] + '\n```\n',
                        CURRENT_DOCUMENT['text'].replace('## Configuring GKI kernels', '## Missing')):
            with self.assertRaises(contract_tool.ContractError):
                contract_tool.document_projection(changed.encode())

    def test_android15_nomount_policy_is_explicit_and_enabled(self):
        target = json.loads(TARGET.read_text())
        contract_tool.validate_target(target)
        for value in ("n", "m", None):
            changed = copy.deepcopy(target)
            if value is None:
                changed["build_profile"].pop("nomount_requested_value")
            else:
                changed["build_profile"]["nomount_requested_value"] = value
            with self.subTest(value=value), self.assertRaisesRegex(contract_tool.ContractError, "retained non-root fields"):
                contract_tool.validate_target(changed)

    def test_authentic_documents_and_repeated_legacy_drift_have_equal_projection(self):
        projections = []
        for item in DOCUMENT_FIXTURE['documents'][:2]:
            raw = item['text'].encode()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), item['sha256'])
            projections.append(contract_tool.document_projection(raw))
        self.assertEqual(*projections)
        text = DOCUMENT_FIXTURE['documents'][1]['text']
        for index in range(3):
            text = text.replace('Legacy kernels may present', f'Legacy-only note {index}.\n\nLegacy kernels may present')
            self.assertEqual(contract_tool.document_projection(text.encode()), projections[0])

    def test_gki_instruction_sibling_after_legacy_subsection_fails_closed(self):
        heading = '## Additional Resources\n'
        sibling = ('### GKI Kernel Considerations (6.6)\n\n'
                   'For GKI 6.6 kernels, the SYSVIPC kABI patch is optional.\n\n')
        for item in DOCUMENT_FIXTURE['documents'][:2]:
            text = item['text']
            self.assertEqual(text.count(heading), 1)
            changed = text.replace(heading, sibling + heading, 1)
            with self.subTest(commit=item['commit']), self.assertRaisesRegex(
                    contract_tool.ContractError, 'reviewed GKI instructions/applicability changed'):
                contract_tool.document_projection(changed.encode())

    def test_relevant_config_structure_and_patch_instructions_fail_closed(self):
        text = DOCUMENT_FIXTURE['documents'][1]['text']
        prefix, gki = text.split('## Configuring GKI Kernels\n', 1)
        changes = [
            ('CONFIG_SYSVIPC=y', 'CONFIG_SYSVIPC=m'),
            ('CONFIG_SYSVIPC=y', ''),
            ('CONFIG_SYSVIPC=y', 'CONFIG_SYSVIPC=y\nCONFIG_SYSVIPC=y'),
            ('CONFIG_SYSVIPC=y', 'CONFIG_SYSVIPC=y\nCONFIG_NEW_REQUIREMENT=y'),
            ('# --- Below configs are optional but recommended ---', ''),
            ('# --- Below configs are optional but recommended ---', '# --- Below configs are optional but recommended ---\n# --- Below configs are optional but recommended ---'),
            ('CONFIG_NETFILTER_XT_MATCH_ADDRTYPE=y\n\n# --- Below configs are optional but recommended ---', '# --- Below configs are optional but recommended ---\nCONFIG_NETFILTER_XT_MATCH_ADDRTYPE=y'),
            ('NOT OPTIONAL', 'OPTIONAL'), ('You **MUST** apply', 'You may apply'),
            ('BELOW 6.12', 'BELOW 6.6'), ('For Kernels 5.10 and BELOW ONLY', 'For Kernels 6.6 and BELOW ONLY'),
            ('fix_sysvipc_kabi_6_7_8.patch)', 'fix_sysvipc_kabi_3_4_5.patch)'),
            ('```makefile', '```makefile\n```\n```makefile'),
            ('```makefile', '~~~makefile'),
        ]
        for before, after in changes:
            self.assertIn(before, gki)
            with self.subTest(change=before), self.assertRaises(contract_tool.ContractError):
                contract_tool.document_projection((prefix+'## Configuring GKI Kernels\n'+gki.replace(before, after, 1)).encode())
        for bad in (text.replace('## Configuring GKI Kernels', '## Missing'),
                    text+'\n## Configuring GKI Kernels\n', text+'\n```\n',
                    text.replace('| 5.15+ | Ideal |', '| 5.15+ | Unsupported |')):
            with self.assertRaises(contract_tool.ContractError):
                contract_tool.document_projection(bad.encode())

    def test_discovery_accepts_authentic_legacy_only_document_advance(self):
        from tools import refresh_source_contract as source
        import tempfile
        original = source.fixed_blob
        docs = {item['commit']: item for item in DOCUMENT_FIXTURE['documents'][:2]}
        patch = DOCUMENT_FIXTURE['patch']
        def blob(repository, commit, path):
            item = docs[commit] if path == contract_tool.EXPECTED_DOCUMENT['path'] else patch
            raw = item['text'].encode()
            return raw, dict(commit=commit, path=path, mode='100644',
                             blob=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest(),
                             sha256=hashlib.sha256(raw).hexdigest())
        def fixed(repository, commit, path, expected):
            if path == contract_tool.EXPECTED_DOCUMENT['path'] or path == patch['path']:
                return original(repository, commit, path, expected)
            return {}
        old, new = docs
        parts = {key: dict(old=old, new=new, old_tree='a'*40, new_tree='b'*40)
                 for key in ('droidspaces', 'kernel_patches', 'baseband_guard')}
        module = mock.Mock(AUDITED_FILES=[])
        module.verify_source.return_value = {}
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(source, 'blob', side_effect=blob), \
                mock.patch.object(source, 'fixed_blob', side_effect=fixed), \
                mock.patch.object(source.git, '_run', return_value=mock.Mock(stdout=('b'*40+'\n').encode())), \
                mock.patch.object(source.importlib.util, 'spec_from_file_location'), \
                mock.patch.object(source.importlib.util, 'module_from_spec', return_value=module):
            result = source.audit(ROOT, dict.fromkeys(parts, pathlib.Path(directory)), parts,
                                  'android15-6.6', pathlib.Path(directory))
        self.assertEqual(result['droidspaces_source_contract']['new']['document']['sha256'], docs[new]['sha256'])


class Gki66ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        WORK.mkdir()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(WORK, ignore_errors=True)

    def setUp(self):
        self.data = json.loads(TARGET.read_text())

    def assert_rejected(self, mutate, message):
        candidate = copy.deepcopy(self.data)
        mutate(candidate)
        with self.assertRaisesRegex(contract_tool.ContractError, message):
            contract_tool.validate_target(candidate)

    def test_generic_profile_rejects_userspace_claim(self):
        self.assertNotIn("android_userspace", self.data)
        for value in (16, 15, None):
            self.assert_rejected(lambda data: data.update(android_userspace=value),
                                 "profile field set changed")
            candidate = copy.deepcopy(self.data)
            candidate["android_userspace"] = value
            refresh = contract_tool._load_refresh_tool()
            with self.assertRaisesRegex(ValueError, "profile field set changed"):
                refresh.validate_config(candidate)

    def test_valid_target_emits_all_structural_requests_in_group_order(self):
        contract_tool.validate_target(self.data)
        requests = contract_tool.contract_requests(self.data)
        self.assertEqual(len(requests), sum(map(len, self.data["droidspaces_contract"]["config_groups"].values())))
        self.assertEqual([group for group, _, _ in requests].count("gki_required"), 6)
        self.assertEqual([group for group, _, _ in requests].count("gki_optional_recommended"), len(self.data["droidspaces_contract"]["config_groups"]["gki_optional_recommended"]))
        self.assertTrue(all(value == "y" for _, _, value in requests))
        self.assertEqual(len({symbol for _, symbol, _ in requests}), len(requests))
        symbols = {symbol for _, symbol, _ in requests}
        self.assertIn("CONFIG_IP_NF_TARGET_REJECT", symbols)
        self.assertTrue({"CONFIG_CGROUP_PIDS", "CONFIG_BRIDGE_NETFILTER", "CONFIG_NF_TABLES"}.isdisjoint(symbols))
        self.assertEqual(self.data["droidspaces_contract"]["symbol_mappings"], {
            "CONFIG_NETFILTER_XT_TARGET_REJECT": "CONFIG_IP_NF_TARGET_REJECT",
        })
        self.assertNotIn(next(iter(self.data["droidspaces_contract"]["symbol_mappings"])), symbols)

    def test_rejects_malformed_duplicate_non_config_and_non_y_requests(self):
        mutations = (
            (lambda value: value["droidspaces_contract"]["config_groups"].update(extra=[]), "group schema"),
            (lambda value: value["droidspaces_contract"]["config_groups"]["gki_required"].append("CONFIG_SYSVIPC"), "duplicate"),
            (lambda value: value["droidspaces_contract"]["config_groups"]["gki_optional_recommended"].__setitem__(0, "USER_NS"), "CONFIG_"),
            (lambda value: value["droidspaces_contract"]["policy"].update(requested_value="m"), "built-in y"),
            (lambda value: value["droidspaces_contract"]["config_groups"]["gki_optional_recommended"].reverse(), "deterministic"),
            (lambda value: value["droidspaces_contract"].update(symbol_mappings={}), "symbol mapping"),
            (lambda value: value["droidspaces_contract"]["symbol_mappings"].update({
                next(iter(value["droidspaces_contract"]["symbol_mappings"])):
                "CONFIG_NETFILTER_XT_TARGET_LOG"
            }), "symbol mapping"),
            (lambda value: value["droidspaces_contract"]["source_capabilities"]["devpts_newinstance"].update(path="fs/devpts/other.c"), "capability"),
        )
        for mutate, message in mutations:
            with self.subTest(message=message):
                self.assert_rejected(mutate, "DroidSpaces reviewed contract groups changed|retained non-root fields")

    def test_rejects_contract_identity_membership_and_build_identity_drift(self):
        mutations = (
            lambda value: value["droidspaces_contract"].update(source_commit="0dca598d53100cdc227fda0748d40dabdc2d0649"),
            lambda value: value["droidspaces_contract"]["document"].update(path="Documentation/moving.md"),
            lambda value: value["droidspaces_contract"]["kmi_patch"].update(sha256="0" * 64),
            lambda value: value["droidspaces_contract"]["config_groups"]["gki_required"].remove("CONFIG_SYSVIPC"),
            lambda value: value["droidspaces_contract"]["config_groups"].update(
                gki_optional_recommended=sorted(
                    value["droidspaces_contract"]["config_groups"]["gki_optional_recommended"]
                    + ["CONFIG_NF_TABLES"])),
            lambda value: value["kernelsu_identity"].update(version=33248),
            lambda value: value["dependencies"].update(bakasu="0" * 40),
            lambda value: value["droidspaces_contract"]["source_capabilities"]["devpts_newinstance"]["required_unique_markers"].update(extra="weak"),
            lambda value: value["build_identity"].update(profile="benchmark"),
            lambda value: value["build_identity"].update(source_short="arbitrary"),
            lambda value: value["build_identity"].update(kernel_release="6.6.142-free-form"),
            lambda value: value["build_identity"].update(artifact_stem="gki-arbitrary"),
            lambda value: value["official_toolchain"].update(name="clang-moving"),
            lambda value: value["build_profile"].update(lto_mode="thin"),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.assert_rejected(mutate, "identity|retained non-root fields|DroidSpaces contract/source pin diverged|DroidSpaces reviewed contract groups changed")

    def test_rejects_build_contract_recalibration_request_in_pending_candidate(self):
        data = json.loads(TARGET.read_text())
        from tools import bakasu_contract
        data["candidate_calibration"] = json.loads(bakasu_contract.RECORD.read_text())["calibration"]
        contract_tool.validate_target(data)
        data["candidate_calibration"]["recalibration_request"] = contract_tool.BUILD_CONTRACT_RECALIBRATION_REQUEST
        with self.assertRaisesRegex(
            contract_tool.ContractError, "BakaSU calibration is malformed"
        ):
            contract_tool.validate_target(data)
        data["candidate_calibration"]["recalibration_request"] = "manual"
        with self.assertRaisesRegex(contract_tool.ContractError, "BakaSU calibration is malformed"):
            contract_tool.validate_target(data)

    def test_rejects_wild_review_release_official_sync_and_manager_drift(self):
        mutations = (
            lambda value: value.update(wild_feature_reference_commit="0" * 40),
            lambda value: value.update(wild_updates_through_commit="0" * 40),
            lambda value: value.update(wild_updates_through_date="2026-08-12"),
            lambda value: value["wild_release_reference"].update(release="r4"),
            lambda value: value["kernelsu_identity"].update(repository="https://example.invalid/root"),
            lambda value: value["kernelsu_identity"].update(commit="0" * 40),
            lambda value: value["kernelsu_identity"].update(version_offset=0),
            lambda value: value["kernelsu_identity"].update(manager="unreviewed"),
            lambda value: value.update(kernelsu_official_sync={"commit": "a" * 40}),
            lambda value: value["dependencies"].update(kernelsu_base="0" * 40),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.assert_rejected(
                    mutate,
                "retained non-root fields|source review metadata differs from ledger|root identity changed|profile field set changed|dependency identity malformed|BakaSU root identity malformed|invalid BakaSU candidate identity",
                )

    def test_devpts_newinstance_source_capability_is_strict_and_fail_closed(self):
        capability = self.data["droidspaces_contract"]["source_capabilities"]
        checkout = WORK / self._testMethodName
        source = checkout / "fs/devpts/inode.c"
        source.parent.mkdir(parents=True)
        markers = capability["devpts_newinstance"]["required_unique_markers"]
        source.write_text("\n".join(markers.values()) + "\n")

        evidence = contract_tool.verify_source_capabilities(checkout, capability)

        observed = evidence["devpts_newinstance"]
        self.assertEqual(observed["path"], "fs/devpts/inode.c")
        self.assertTrue(observed["observed"])
        self.assertEqual(observed["unique_marker_occurrences"], {name: 1 for name in markers})

        source.write_text(source.read_text().replace(markers["mount_option_handler"], "", 1))
        with self.assertRaisesRegex(contract_tool.ContractError, "mount_option_handler.*exactly once"):
            contract_tool.verify_source_capabilities(checkout, capability)
        source.write_text("\n".join(markers.values()) + "\n" + markers["mount_option_handler"] + "\n")
        with self.assertRaisesRegex(contract_tool.ContractError, "mount_option_handler.*exactly once"):
            contract_tool.verify_source_capabilities(checkout, capability)

    def test_pinned_checkout_verifier_accepts_exact_bytes_and_rejects_drift(self):
        checkout = WORK / "checkout"
        checkout.mkdir()
        document = checkout / "Documentation/Kernel-Configuration.md"
        patch = checkout / contract_tool.EXPECTED_PATCH['path']
        document.parent.mkdir(parents=True)
        patch.parent.mkdir(parents=True)
        document.write_bytes(DOCUMENT_FIXTURE['documents'][1]['text'].encode())
        patch.write_bytes(DOCUMENT_FIXTURE['patch']['text'].encode())
        fixture = {
            "document": {"path": document.relative_to(checkout).as_posix(),
                         "sha256": hashlib.sha256(document.read_bytes()).hexdigest()},
            "kmi_patch": copy.deepcopy(contract_tool.EXPECTED_PATCH),
            "config_groups": copy.deepcopy(contract_tool.EXPECTED_GROUPS),
        }
        verified = contract_tool.verify_pinned_files(checkout, fixture)
        self.assertEqual(verified, {"document": document, "kmi_patch": patch})
        fixture["config_groups"] = contract_tool.NAT6_GROUPS
        with self.assertRaisesRegex(contract_tool.ContractError, "document/profile groups"):
            contract_tool.verify_pinned_files(checkout, fixture)
        fixture["config_groups"] = contract_tool.EXPECTED_GROUPS
        original = document.read_bytes()
        changed = original.replace(b'NOT OPTIONAL', b'OPTIONAL')
        document.write_bytes(changed)
        fixture['document']['sha256'] = hashlib.sha256(changed).hexdigest()
        with self.assertRaisesRegex(contract_tool.ContractError, 'GKI instructions'):
            contract_tool.verify_pinned_files(checkout, fixture)
        document.write_bytes(original)
        fixture['document']['sha256'] = hashlib.sha256(original).hexdigest()
        resources = checkout/'Documentation/resources'
        real_resources = checkout/'real-resources'
        resources.rename(real_resources)
        resources.symlink_to(real_resources, target_is_directory=True)
        with self.assertRaisesRegex(contract_tool.ContractError, 'regular non-symlink'):
            contract_tool.verify_pinned_files(checkout, fixture)
        resources.unlink()
        real_resources.rename(resources)
        patch.write_bytes(b"drifted patch bytes\n")
        with self.assertRaisesRegex(contract_tool.ContractError, "SHA-256 mismatch"):
            contract_tool.verify_pinned_files(checkout, fixture)
        patch.unlink()
        patch.symlink_to(document)
        with self.assertRaisesRegex(contract_tool.ContractError, "regular non-symlink"):
            contract_tool.verify_pinned_files(checkout, fixture)


if __name__ == "__main__":
    unittest.main()
