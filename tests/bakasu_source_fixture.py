"""Pinned upstream source bytes for source-boundary tests; no build evidence."""
import json
import tempfile
from pathlib import Path
from tools import bakasu_contract, bakasu_source

FIXTURE = Path(__file__).resolve().parent / 'fixtures/bakasu-9097b1a1'


def prepare_source(root):
    checkout = root / 'kernel/BakaSU'
    for relative in (*bakasu_source.IMMUTABLE, 'kernel/Kbuild', 'kernel/tools/susfs_compat.mk'):
        source = FIXTURE / relative
        raw = (json.loads(source.with_suffix('.c.json').read_text()).encode()
               if relative.endswith('ksud_integration.c') else source.read_bytes())
        target = checkout / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    evidence = bakasu_source.apply(checkout)
    (root / 'bakasu-source.json').write_text(json.dumps(evidence))
    (root / 'bakasu-pin-integrity.json').write_text(json.dumps(dict(
        schema_version=1, policy='frozen-immutable-pins', identity=bakasu_contract.identity(), phases=['pre_build'])))
    return evidence


CANDIDATE_FIXTURE = Path(__file__).resolve().parent / 'fixtures/bakasu-896e8981'
# Version metadata below is deliberately a test input, not upstream ancestry proof.
CANDIDATE_IDENTITY = dict(commit='896e8981e0ed76ec14d1dcb39ab793438b304886',
                          commit_count=4600, tag='v4.2.0-rc3',
                          tag_commit=bakasu_source.TAG_COMMIT)


def prepare_candidate(checkout):
    for relative in bakasu_source.SOURCE_PATHS:
        source = CANDIDATE_FIXTURE / relative
        raw = (json.loads(source.with_suffix('.c.json').read_text()).encode('utf-8')
               if relative in ('kernel/feature/selinux_hide.c', 'kernel/runtime/ksud_integration.c')
               else source.read_bytes())
        target = checkout / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)


def candidate_source(identity=CANDIDATE_IDENTITY):
    hashes = json.loads((CANDIDATE_FIXTURE / 'source.json').read_text())['hashes']
    with tempfile.TemporaryDirectory() as directory:
        checkout = Path(directory)
        prepare_candidate(checkout)
        return bakasu_source.candidate(checkout, identity, hashes)


def prepare_selected(root, workspace, family):
    """Materialize the selected immutable source closure for real package validation."""
    source = bakasu_contract.selected_source(workspace, family)
    checkout = root / 'kernel/BakaSU'
    for relative, text in source['files'].items():
        target = checkout / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = source.get('modes', {}).get(relative, '100644')
        if mode == '120000':
            target.symlink_to(text)
        else:
            target.write_text(text)
            target.chmod(int(mode, 8) & 0o777)
    evidence = bakasu_source.apply(checkout, source=source)
    (root / 'bakasu-source.json').write_text(json.dumps(evidence))
    from tools import android12_bakasu_source as closure
    from tools import selinux_hide_compat as hide, susfs_current_pair as priority
    for name in closure.HASHES:
        if name in bakasu_source.SOURCE_PATHS or name == 'kernel/include/uapi':
            continue
        raw = source['files'][name].encode()
        derived = hide.android15_native_dependency(name, raw)
        if name in priority.BAKA_HASHES and (family == 'android15' or name != 'kernel/selinux/selinux.h'):
            derived = priority.adapt_baka(name, raw.decode(), **({'source': source} if family == 'android15' else {})).encode()
        (checkout / name).write_bytes(derived)
    producer = hide.android12_producer if family == 'android12' else hide.android15_producer
    (checkout / 'kernel/feature/selinux_hide.c').write_text(producer(source))
    profile = bakasu_contract.workspace_profile(workspace, family)
    (root / 'bakasu-pin-integrity.json').write_text(json.dumps(dict(
        schema_version=1, policy='frozen-immutable-pins', identity=profile['kernelsu_identity'],
        phases=['pre_build', 'post_compile', 'pre_package'])))
    return evidence
