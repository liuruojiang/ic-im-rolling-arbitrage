"""Run the declared daily regression in an isolated, bounded child process."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
PRICE_LEDGER_MANIFEST = ROOT / 'docs/icim_price_ledger_20261221_v1_manifest.json'
BAND_V2_MANIFEST = ROOT / 'docs/icim_valuation_basis_band_20261221_v2_manifest.json'
REVISION_MANIFEST = ROOT / 'docs/icim_valuation_basis_band_20261221_v1_manifest.json'
MONTHLY_PUT_V2_MANIFEST = ROOT / 'docs/icim_monthly_put_20261218_v2_manifest.json'
MONTHLY_PUT_MANIFEST = ROOT / 'docs/icim_monthly_put_20261218_v1_manifest.json'
INTRADAY_V2_MANIFEST = ROOT / 'docs/icim_intraday_carry_20261215_v2_manifest.json'
INTRADAY_CARRY_MANIFEST = ROOT / 'docs/icim_intraday_carry_20261215_v1_manifest.json'
QUOTE_CONTRACT_MANIFEST = ROOT / 'docs/icim_510500_quote_contract_20261204_v1_manifest.json'
SINA_CLOSE_IDENTITY_MANIFEST = ROOT / 'docs/icim_510500_sina_close_identity_20261204_v1_manifest.json'
PAIRED_SOURCE_AUDIT_MANIFEST = ROOT / 'docs/icim_510500_paired_source_audit_20261204_v2_manifest.json'
PAIRED_SOURCE_MANIFEST = ROOT / 'docs/icim_510500_paired_source_20261204_v1_manifest.json'
FIX12_REPAIR_V4_MANIFEST = ROOT / 'docs/ic_im_fix12_adversarial_repair_20261203_v4_manifest.json'
FIX12_REPAIR_V3_MANIFEST = ROOT / 'docs/ic_im_fix12_adversarial_repair_20261203_v3_manifest.json'
FIX12_REPAIR_MANIFEST = ROOT / 'docs/ic_im_fix12_adversarial_repair_20261203_v2_manifest.json'
FIX12_MANIFEST = ROOT / 'docs/ic_im_fix12_three_rules_20261203_v1_manifest.json'
SAME_SESSION_V2_MANIFEST = ROOT / 'docs/ic_im_same_session_fear_20261202_v2_manifest.json'
SAME_SESSION_MANIFEST = ROOT / 'docs/ic_im_same_session_fear_20261202_v1_manifest.json'
FEAR_FORMAL_PAGE_MANIFEST = ROOT / 'docs/ic_im_fear_formal_page_20261202_v1_manifest.json'
CLOSE_OBSERVATION_MANIFEST = ROOT / 'docs/ic_im_report_close_observation_20261124_v3_manifest.json'
CLOSE_CURVE_MANIFEST = ROOT / 'docs/ic_im_report_close_curve_20261124_v2_manifest.json'
INDEX_BASIS_MANIFEST = ROOT / 'docs/ic_im_report_index_basis_20261124_v1_manifest.json'
PRIOR_MASTER_MANIFEST = ROOT / 'docs/ic_im_previous_session_master_20261123_v1_manifest.json'
MONTHLY_OLD_LEG_MANIFEST = ROOT / 'docs/ic_im_monthly_old_leg_and_failure_digest_20261120_v1_manifest.json'
TENOR_MANIFEST = ROOT / 'docs/ic_im_report_tenor_spreads_20261120_v1_manifest.json'
HELD_CLOSE_V2_MANIFEST = ROOT / 'docs/ic_im_held_put_close_20261113_v2_manifest.json'
HELD_CLOSE_MANIFEST = ROOT / 'docs/ic_im_held_put_close_20261113_v1_manifest.json'
COMPAT_MANIFEST = ROOT / 'docs/ic_im_expert_release_20261112_v2_manifest.json'
EXPERT_MANIFEST = ROOT / 'docs/ic_im_expert_release_20261112_manifest.json'
ROUND2_MANIFEST = ROOT / 'docs/ic_im_fear_source_round2_20261109_manifest.json'
AUDIT_MANIFEST = ROOT / 'docs/ic_im_fear_source_adversarial_20261109_manifest.json'
SPLIT_MANIFEST = ROOT / 'docs/ic_im_fear_source_split_20261109_manifest.json'
MANIFEST = PRICE_LEDGER_MANIFEST if PRICE_LEDGER_MANIFEST.exists() else BAND_V2_MANIFEST if BAND_V2_MANIFEST.exists() else REVISION_MANIFEST if REVISION_MANIFEST.exists() else MONTHLY_PUT_V2_MANIFEST if MONTHLY_PUT_V2_MANIFEST.exists() else MONTHLY_PUT_MANIFEST if MONTHLY_PUT_MANIFEST.exists() else INTRADAY_V2_MANIFEST if INTRADAY_V2_MANIFEST.exists() else INTRADAY_CARRY_MANIFEST if INTRADAY_CARRY_MANIFEST.exists() else QUOTE_CONTRACT_MANIFEST if QUOTE_CONTRACT_MANIFEST.exists() else SINA_CLOSE_IDENTITY_MANIFEST if SINA_CLOSE_IDENTITY_MANIFEST.exists() else PAIRED_SOURCE_AUDIT_MANIFEST if PAIRED_SOURCE_AUDIT_MANIFEST.exists() else PAIRED_SOURCE_MANIFEST if PAIRED_SOURCE_MANIFEST.exists() else FIX12_REPAIR_V4_MANIFEST if FIX12_REPAIR_V4_MANIFEST.exists() else FIX12_REPAIR_V3_MANIFEST if FIX12_REPAIR_V3_MANIFEST.exists() else FIX12_REPAIR_MANIFEST if FIX12_REPAIR_MANIFEST.exists() else FIX12_MANIFEST if FIX12_MANIFEST.exists() else SAME_SESSION_V2_MANIFEST if SAME_SESSION_V2_MANIFEST.exists() else SAME_SESSION_MANIFEST if SAME_SESSION_MANIFEST.exists() else FEAR_FORMAL_PAGE_MANIFEST if FEAR_FORMAL_PAGE_MANIFEST.exists() else CLOSE_OBSERVATION_MANIFEST if CLOSE_OBSERVATION_MANIFEST.exists() else CLOSE_CURVE_MANIFEST if CLOSE_CURVE_MANIFEST.exists() else INDEX_BASIS_MANIFEST if INDEX_BASIS_MANIFEST.exists() else PRIOR_MASTER_MANIFEST if PRIOR_MASTER_MANIFEST.exists() else MONTHLY_OLD_LEG_MANIFEST if MONTHLY_OLD_LEG_MANIFEST.exists() else TENOR_MANIFEST if TENOR_MANIFEST.exists() else HELD_CLOSE_V2_MANIFEST if HELD_CLOSE_V2_MANIFEST.exists() else HELD_CLOSE_MANIFEST if HELD_CLOSE_MANIFEST.exists() else COMPAT_MANIFEST if COMPAT_MANIFEST.exists() else EXPERT_MANIFEST if EXPERT_MANIFEST.exists() else ROUND2_MANIFEST if ROUND2_MANIFEST.exists() else AUDIT_MANIFEST if AUDIT_MANIFEST.exists() else SPLIT_MANIFEST if SPLIT_MANIFEST.exists() else ROOT / 'docs/ic_im_daily_release_20261023_repairs_v3_r3_manifest.json'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def bindings(manifest):
    names = set(manifest['files']) | set(manifest.get('support_files', {})) | set(manifest.get('fixture_sha256', {})) | set(manifest['required_local_tests']) | set(manifest['required_test_helpers'])
    names |= {'run_ic_im_v1_4_delivery_tests.py', '_icim_delivery_test_worker.py',
              'icim_delivery_test_evidence.py', MANIFEST.relative_to(ROOT).as_posix(),
              'docs/icim_delivery_legacy_fixtures_20261023.json', 'docs/icim_delivery_pytest.ini',
              'docs/icim_historical_deselections_20261023.json'}
    return {name: sha(ROOT / name) for name in sorted(names)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out-dir', type=Path, required=True)
    args = parser.parse_args()
    target = args.out_dir.resolve()
    if target == ROOT or (ROOT / 'runtime').resolve() in [target, *target.parents]:
        raise RuntimeError('test output must be a separate disposable directory')
    target.mkdir(parents=True, exist_ok=False)
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    assert manifest['schema'] == 'icim_audited_daily_release_v1'
    assert manifest['daily_gate_outer_timeout_seconds'] == 60
    before = bindings(manifest)
    assert all(before[name] == value for name, value in manifest['files'].items()), 'unverified production source'
    assert all(before[name] == value for name, value in manifest.get('support_files', {}).items()), 'unverified production support'
    assert all(before[name] == value for name, value in manifest.get('fixture_sha256', {}).items()), 'unverified test fixture'
    registered = manifest['historical_exclusion_registry']
    # The exact registry bytes are shipped separately, avoiding JSON formatting
    # assumptions when validating its unchanged historical identity.
    assert sha(ROOT / 'docs/icim_historical_deselections_20261023.json') == manifest['historical_exclusion_registry_sha256']
    assert registered == json.loads((ROOT / 'docs/icim_historical_deselections_20261023.json').read_text(encoding='utf-8'))
    tests = manifest['required_local_tests']
    expected_count = {'20261221-price-ledger-v1':79, '20261221-valuation-basis-band-v2':76, '20261221-valuation-basis-band-v1':75, '20261218-monthly-put-v2':74, '20261218-monthly-put-v1':74, '20261215-intraday-carry-v2':74, '20261215-intraday-carry-v1':74, '20261204-510500-quote-contract-v1':73, '20261204-510500-sina-close-identity-v1':72, '20261204-510500-paired-source-audit-v2':71, '20261204-510500-paired-source-v1':71, '20261203-fix12-adversarial-repair-v4':70, '20261203-fix12-adversarial-repair-v3':70, '20261203-fix12-adversarial-repair-v2':70, '20261203-fix12-three-rules-v1':70, '20261202-same-session-fear-v2':69, '20261202-same-session-fear-v1':69, '20261202-fear-formal-page-v1':67, '20261124-report-close-observation-v3':66, '20261124-report-close-curve-v2':65, '20261124-report-index-basis-v1':64, '20261123-previous-session-master-v1':63, '20261120-monthly-old-leg-digest-v1':62, '20261120-report-tenor-spreads-v1':61, '20261113-held-put-close-v2':59, '20261113-held-put-close-v1':59, '20261112-expert-review-v5-r3':56, '20261112-expert-review-v5-r2':56, '20261109-fear-source-round2-v3':49, '20261109-fear-source-adversarial-v2':49, '20261109-fear-source-split-v1':48, '20261023-redteam-repairs-v3-r3':47}[manifest['release']]
    assert len(tests) == len(set(tests)) == expected_count
    allowed = [node for node in registered if node.split('::', 1)[0] in tests]
    assert manifest['daily_gate_deselections'] == allowed
    selected = list(tests)
    for node in allowed:
        selected += ['--deselect', node]
    (target / 'source_before.json').write_text(json.dumps(before, indent=2), encoding='utf-8')
    # Keep test state inside the requested audit output, away from production
    # and away from the system drive's continuously accumulating temp tree.
    disposable = target / 'isolated_temp'
    disposable.mkdir(mode=0o777)
    env = {**os.environ, 'ICIM_TEST_OUTPUT_DIR': str(target), 'PYTHONIOENCODING': 'utf-8',
           'PYTHONDONTWRITEBYTECODE': '1', 'ICIM_STATE_DIR': str(disposable / 'state'),
           'TEMP': str(disposable), 'TMP': str(disposable),
           'ICIM_REQUIRE_MIGRATION': '0', 'ICIM_DISABLE_EVIDENCE_CAPTURE': '1',
           'ICIM_DISABLE_INTERNAL_REFRESH': '1'}
    log = target / 'process_output.txt'
    with log.open('w', encoding='utf-8') as stream:
        child = subprocess.Popen([sys.executable, '-B', '-X', 'utf8', str(ROOT / '_icim_delivery_test_worker.py'), *selected],
            cwd=ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT,
            start_new_session=os.name != 'nt',
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0)
        try:
            status = child.wait(timeout=60)
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(child.pid), '/T', '/F'], capture_output=True)
            else:
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            (target / 'timeout.json').write_text(json.dumps({'timeout_seconds': 60, 'status': 'rejected'}), encoding='utf-8')
            raise RuntimeError('complete daily test suite exceeded the 60-second child limit')
    after = bindings(manifest)
    (target / 'source_after.json').write_text(json.dumps(after, indent=2), encoding='utf-8')
    import icim_delivery_test_evidence as gate
    counts = gate.validate_run(target / 'regression.xml', process_exit_code=status,
                               source_before=before, source_after=after)
    artifacts = ['regression.xml', 'regression.txt', 'source_before.json', 'source_after.json', 'test_run.json', 'collection.json']
    receipt = {'exit_code': status, 'source_before_equals_after': before == after,
               'source_files': len(before), 'counts': counts,
               'artifacts': {name: sha(target / name) for name in artifacts}}
    (target / 'receipt.json').write_text(json.dumps(receipt, indent=2), encoding='utf-8')
    gate.validate_receipt(target)
    print(json.dumps({'status': 'PASS', 'counts': counts, 'deselected': len(allowed),
                      'release': manifest['release'], 'bound_files': len(before)}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
