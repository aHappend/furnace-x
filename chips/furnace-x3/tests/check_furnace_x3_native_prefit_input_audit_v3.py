#!/usr/bin/env python3
'''Audit project-local input bindings without running native or physical checks.'''

import hashlib
import json
from pathlib import Path
import stat
import sys
import tempfile


REPORT = 'evidence/preparation/furnace_x3_native_prefit_input_audit_v3_result.json'
BOARD = 'fpga/board_hil.json'
REGRESSION = 'evidence/preparation/furnace_x3_native_prefit_regression_result.json'
PROSPECTIVE = 'evidence/preparation/native-prefit-prospective-regression.json'
HISTORICAL = 'evidence/preparation/prospective-vs-historical-ruling-regression.json'
BOARD_SHA = 'd260347f1bade7d9d50e0c1fcd84b1297cd9c57889aa69cde4dbd2bf45d2034a'
WORKLOAD_SHA = '62f973763357bc63130f23fd30ccf782d4ae9018dc3729460e17df8caf61bf7b'
RPD_SHA = '3e1989dafef1cea7aaf0773eecd7e98aad34a3cfc3b1acfcc4545c2d2281c884'
PAYLOAD_SHA = '80a56abb3ec6b4e6c83cfd419184107a6d476a3141542566155ad741106efcb3'
RULING_SHA = '956f9ad6a6316df15cd14e6246651399463fbe4ecdb39ad30a86b32424b2efbf'

ANCHORS = (
    (BOARD, BOARD_SHA, 'admitted NETSYS17 board binding'),
    (REGRESSION, 'a4527d8aa8607253c683b5243b9d69ce898e211dda157eee7f239a1bb70f33ca',
     'recorded board-free regression'),
    (PROSPECTIVE, '6ca1b2a11d778067be25531882e9a49df2a9de0b64ba9e0d1190b30000abdad1',
     'authenticated_runtime_host_daemon'),
    (HISTORICAL, '65687642a3b661786321163d3a0d8b78836fc258cc8df6f39e586211909a57d5',
     'authenticated_runtime_host_daemon'),
)

CONFIG = ('tests/platform_config.json', '575085418d52c285bf589fc34d53824300a990c6ab9a4a81161475adcb1c60d4')
HOST_API = ('platform-inputs/netsys17/host-board-reference.json',
            'b75bcce124d1345d4611d2b7e258a1ecb6abc9a1836ff324fb5fd7da04d95333')
BUSINESS = ('tests/business-test.ps1', '9832fca5fa6e82d653f6f0bc5a632f17a52fcb4ac313f223cfdafeccd2d8660a')
COMPANION = ('tests/Workload.cs', WORKLOAD_SHA)
POLICY_SOURCE = ('evidence/preparation/test_prospective_native_prefit.py',
                 '9baaedf11ef994ec8864af092d8822dbd0e2426edb0835626ba38778ba268adb')
LEGACY_ORACLE = ('tests/run-0002/furnace_x3_hil_oracle_v2.json',
                 'b5579bc971a9314ed9dbcd12a44c05032301facdb3802a3f0ecaa1a8ce2d7b86')
EXTENDED_ORACLE = ('tests/hil_v3/oracle.json', 'd1ba4308752737eae319f6ffd6f5476f8aa3b629bfb9ad62563ec9c6c05c0be1')

FIT_INPUTS = (
    ('fpga/quartus_gate.json', '8bafc88c0c700f70cdb49dd3d84e3ec73f4afa9dc3a9c2d9795fa6af5ec3fff8', 'Quartus gate declaration'),
    ('fpga/longspeak/LongsPeak_Role.qpf', 'a2b0c3613cbdb8be7b7d2cf2cecada165b8d113bad2247eb8bd2a9782ca81712', 'LongsPeak Quartus project'),
    ('fpga/longspeak/LongsPeak_Role.qsf', '21c4397efa1a5a1300e1e9aed7b21a2e84b3bd5079d1ac50c666b317170a8060', 'LongsPeak Quartus project'),
    ('fpga/longspeak/make_rpd.cof', '8e3dc3178986b4d6d3bdaabb646edb9aeb2dbd90b4981f9c2ac7ea0f9fa6933b', 'LongsPeak RPD conversion input'),
    ('fpga/longspeak/SoftShell.sv', '95ebb76c8cb62db3ab2781792b72f95812ce2c2a16e3218fb9f4f7d06b9da3a6', 'platform SoftShell'),
    ('fpga/longspeak/Types/ShellTypes.sv', 'af7f6e8509e0fd4c147ee530f6266947b37eedebed0193b49e494344768be21b', 'platform SoftShell'),
    ('fpga/longspeak/longspeak_dma_cdc.sv', '3a93594fd16d298257c26cd4b69077c52343f1d1767a86924fe69f71111bffc0', 'platform DMA CDC'),
    ('rtl/vulcan_role.sv', 'abe1b275ca3549b5e3fc1f152fd0c6fe7fe67e0669a955bfa0d9bafe84bc3993', 'Designer role'),
    ('rtl/vulcan_role.sdc', 'a03ed56bd1496caa80ec4a749eef4ab9871903db4af1e53eb6ba678d1d312ca8', 'Designer role'),
    ('rtl/longspeak_sources.json', '392ebeb37e5b24608d473dc9a87682fa05cda45ea37e0b014716f5c40e38a990', 'Designer ordered source manifest'),
)
FROZEN_INPUTS = (
    ('tests/run-0002/furnace_x3_golden_v2.bin', '82215709003732f7546b06c9345fe35da7d07aa4c93bb5ecc3435ff120e2582c', 'frozen regression oracle'),
    ('tests/run-0002/furnace_x3_oracle_order_v2.bin', 'a1fce4363854ff888cff4b8e7875d600c2682390412a8cf79b37d0b11148b0fa', 'frozen regression order'),
    ('tests/hil_v3/verify_board_binding.py', '14efdd8f124d67174313285e65affdfc3aa764d56eac82ceabc8e5494dba19cb', 'retained SG/CRC binding audit source'),
)
VECTOR_IDS = (
    'one_byte', 'nine_split', 'udp_cross_beat', 'crc_edges_ipv6_classifier',
    'sg_reject_recover', 'ring_wrap_multi_queue', 'sg_4096_sequence',
    'sg_9216_sequence', 'crc_standard_answers', 'crc_tail_01_31',
    'crc_tail_32_63', 'crc_bitflip',
)
NATIVE_CASES = (
    'strict_prior_publication_accepted', 'equal_time_rejected',
    'late_publication_rejected', 'missing_ruling_rejected',
    'stale_reviewer_digest_rejected', 'changed_rpd_payload_or_workload_rejected',
)
RESERVED = {'.vulcan', '.tooling', '.git', 'VULCAN'}


def project_path(name):
    parts = name.split('/')
    if '\\' in name or any(part in RESERVED or part in ('', '.', '..') for part in parts):
        raise ValueError('not an allowed project-relative path')
    path = Path('.')
    for part in parts:
        path /= part
        if path.is_symlink():
            raise ValueError('symbolic link in audit path')
    return path


class Audit:
    def __init__(self):
        self.inputs = []
        self.errors = []
        self.files = {}

    def expect(self, condition, path, detail):
        if not condition:
            self.errors.append({'path': path, 'detail': detail})

    def bind(self, name, digest, producer, declared_by):
        entry = {'path': name, 'expected_sha256': digest, 'producer': producer,
                 'declared_by': declared_by}
        self.inputs.append(entry)
        if name not in self.files:
            try:
                path = project_path(name)
                if not stat.S_ISREG(path.stat().st_mode):
                    raise ValueError('not a regular file')
                raw = path.read_bytes()
            except FileNotFoundError:
                self.files[name] = ('missing', 'declared file is absent', None)
            except (OSError, ValueError) as exc:
                detail = exc.strerror if isinstance(exc, OSError) else str(exc)
                self.files[name] = ('unreadable', detail or type(exc).__name__, None)
            else:
                self.files[name] = ('read', hashlib.sha256(raw).hexdigest(), raw)
        state, detail, raw = self.files[name]
        if state != 'read':
            entry.update(status=state, detail=detail)
        elif detail != digest:
            entry.update(status='sha256_mismatch', actual_sha256=detail)
        else:
            entry.update(status='verified', actual_sha256=detail)
            return raw
        return None

    def document(self, path, digest, producer):
        raw = self.bind(path, digest, producer, 'reviewed reference SHA-256')
        if raw is not None:
            try:
                doc = json.loads(raw.decode('utf-8'))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self.expect(False, path, str(exc))
            else:
                if isinstance(doc, dict):
                    return doc
                self.expect(False, path, 'expected a JSON object')
        return None


def binding(pin):
    return {'path': pin[0], 'sha256': pin[1]}


def audit_board(audit, board):
    audit.bind(*CONFIG, 'NETSYS17 collector configuration', BOARD)
    audit.bind(*HOST_API, 'NETSYS17 platform host-board reference publication', BOARD)
    audit.bind(*BUSINESS, 'NETSYS17 host workload script', BOARD)
    audit.bind(*COMPANION, 'NETSYS17 host workload companion', BOARD)
    audit.bind('tests/collector.py', '3ade62778b9763ec0bf34d46e67107d4906033e9de1e4369bbac802a95784bee',
               'project native collector entry point', BOARD)
    audit.bind(*LEGACY_ORACLE, 'independent legacy workload oracle', BOARD)
    audit.bind(*EXTENDED_ORACLE, 'independent extended workload oracle', BOARD)
    if board is None:
        return

    native = board['native_collector']
    audit.expect(native['configuration'] == binding(CONFIG), BOARD, 'collector configuration binding changed')
    audit.expect(native['api_sources'] == [binding(HOST_API)], BOARD, 'platform API binding changed')
    audit.expect(native['workload_sources'] == {'business_script': binding(BUSINESS),
                                                'companion': binding(COMPANION)},
                 BOARD, 'host workload binding changed')
    audit.expect(native['argv'] == ['python3', 'tests/collector.py', '--config', CONFIG[0]],
                 BOARD, 'native collector declaration changed')
    audit.expect(board['expected_magic_hex'] == '0x4655524e41434558' and board['runs'] == 3,
                 BOARD, 'magic or three-run workload declaration changed')
    plan = board['experiment_plan']
    audit.expect(plan['protocol'] == 'reviewed-native-v1' and plan['workload_protocol'] == 'softreg-readback/v1',
                 BOARD, 'workload protocol changed')
    vectors = plan['vectors']
    audit.expect(tuple(vector['id'] for vector in vectors) == VECTOR_IDS, BOARD,
                 'admitted twelve-vector order or membership changed')
    for vector in vectors:
        vector_id = vector['id']
        oracle = LEGACY_ORACLE if vector_id in VECTOR_IDS[:3] else EXTENDED_ORACLE
        audit.expect(vector['oracle_source'] == binding(oracle), BOARD, f'{vector_id}: oracle binding changed')
        audit.expect(vector['comparison'] == {'format': 'bytes'}, BOARD, f'{vector_id}: byte comparison required')
        item = vector['input']
        audit.bind(item['path'], item['sha256'], f'admitted workload vector {vector_id}', BOARD)
        item = vector['expected']
        audit.bind(item['path'], item['sha256'], oracle[0], BOARD)


def audit_records(audit, records):
    audit.bind(*POLICY_SOURCE, 'Runtime-host readable test-source publication', PROSPECTIVE)
    regression, prospective, historical = (records[path] for path in (REGRESSION, PROSPECTIVE, HISTORICAL))
    if regression is not None:
        pinned = {'rpd_sha256': RPD_SHA, 'programming_payload_sha256': PAYLOAD_SHA,
                  'board_hil_sha256': BOARD_SHA, 'workload_cs_sha256': WORKLOAD_SHA,
                  'ruling_sha256': RULING_SHA}
        for key, digest in pinned.items():
            audit.expect(regression['recorded_input_bindings'].get(key) == digest,
                         REGRESSION, f'recorded binding differs: {key}')
        audit.expect(regression['board_free_only'] is True and
                     regression['attempt_28_historical_status'] == 'late',
                     REGRESSION, 'record is not board-free or does not preserve the historical exception')
        audit.expect(all(case in regression for case in NATIVE_CASES), REGRESSION,
                     'recorded native case links are incomplete')

    for path, record in ((PROSPECTIVE, prospective), (HISTORICAL, historical)):
        if record is not None:
            audit.expect(record['evaluated_by'] == 'authenticated_runtime_host_daemon' and
                         record['execution_authority'] is False and record['engineering_acceptance'] is False,
                         path, 'record is not non-authorizing Runtime-host evidence')
    if prospective is not None:
        audit.expect((prospective['readable_test_source_path'], prospective['readable_test_source_sha256']) == POLICY_SOURCE,
                     PROSPECTIVE, 'readable test-source binding changed')
        audit.expect('live_native_prefit_context_status' in prospective and
                     prospective['live_native_prefit_context_status'] is None,
                     PROSPECTIVE, 'Runtime native prefit context must remain recorded as null')
        audit.expect(prospective['live_historical_attempt_28_status'] == 'late', PROSPECTIVE,
                     'historical attempt 28 must remain late')
    if historical is not None:
        audit.expect(historical['live_furnace_x3_historical_attempt_28_status'] == 'late', HISTORICAL,
                     'historical attempt 28 must remain late')

    bindings = {'sha256': RULING_SHA, 'bound_image_sha256': PAYLOAD_SHA,
                'programming_payload_sha256': PAYLOAD_SHA, 'bound_board_hil_sha256': BOARD_SHA,
                'workload_companion_sha256': WORKLOAD_SHA, 'capability': 'sha_padding_digest',
                'detector_sha256': '47698817202a7cb602970fb3211011c18bd72287d9cdec71b595938e5ae2d99d',
                'abi_sha256': '171feea6891689b86e781475f09f0224ee676bf82a47425fe1ed8b8ad890381b',
                'historical_board_hil_status': 'late'}
    for path, record, field in (
        (PROSPECTIVE, prospective, 'live_prospective_enforce_board_stress_policy'),
        (HISTORICAL, historical, 'live_furnace_x3_prospective_ruling'),
    ):
        if record is not None:
            ruling = record[field]
            for key, value in bindings.items():
                audit.expect(ruling.get(key) == value, path, f'recorded ruling binding differs: {key}')
            audit.expect(ruling['applicable'] is False, path, 'recorded silicon SHA applicability changed')


def write_report(report):
    target = project_path(REPORT)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=target.parent,
                                         prefix=target.name + '.', delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(report, handle, indent=2, sort_keys=True)
            handle.write('\n')
        temporary.replace(target)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    audit = Audit()
    records = {path: audit.document(path, digest, producer) for path, digest, producer in ANCHORS}
    audit_board(audit, records[BOARD])
    audit_records(audit, records)
    for path, digest, producer in FIT_INPUTS + FROZEN_INPUTS:
        audit.bind(path, digest, producer, 'reviewed project inventory')
    passed = not audit.errors and all(item['status'] == 'verified' for item in audit.inputs)
    prospective = records[PROSPECTIVE]
    report = {
        'schema': 'vulcan-furnace-x3-native-prefit-input-audit/v1',
        'run': 'run-0002',
        'contract_sha256': '825b3864e395174f201dcdfb165c0f6c46d0c9072bc70b3c9f877fe222c92e51',
        'scope': 'board-free project input audit',
        'input_audit_status': 'passed' if passed else 'failed',
        'inputs': audit.inputs,
        'errors': audit.errors,
        'native_cases': dict.fromkeys(NATIVE_CASES, 'not_run'),
        'physical_admission': 'not_evaluated',
        'execution_authority': False,
        'engineering_acceptance': False,
        'retained_not_rechecked': {
            'runtime_native_prefit_context': {
                'source': PROSPECTIVE,
                'record_read': prospective is not None,
                'recorded_status': None if prospective is None else prospective.get('live_native_prefit_context_status'),
                'scope_note': 'Board-free regression flags, Runtime policy views and recorded unit tests are not native readiness or bound-byte mutation evidence.',
            },
            'attempt_0020': {
                'producer': 'attempt-0020 native Quartus 17.1 four-corner STA and prepared-project/v1 App2 RPD',
                'binding_record': REGRESSION,
                'full_shell_setup_ns': 0.105,
                'full_shell_hold_ns': 0.012,
                'rpd_bytes': 134217728,
                'rpd_sha256': RPD_SHA,
                'programming_payload_sha256': PAYLOAD_SHA,
                'direct_artifact_check': 'not_run: no eligible project-relative STA, RPD or programming payload publication declared',
            },
            'attempt_0028': {
                'historical_status': 'late',
                'use': 'functional and restoration evidence only',
                'byte_exact_comparisons': 36,
                'mismatches': 0,
                'app1_restored_magic_hex': '0x4655524e41435831',
                'process_retirement': 'retained',
            },
            'coverage': {
                'declared_vectors': 12,
                'retained_stress_scale_vectors': 9,
                'must_remain_enforced': ['scatter_gather_dma', 'wide_beat_crc_dma'],
                'silicon_sha': 'inapplicable to this fitted image per call-0031; CRC and host hashing are not substitutes',
            },
            'prospective_publication': {
                'status': 'not_evaluated',
                'required': 'Runtime timestamped shared review-evidence receipt bound to the call-0031 ruling, active contract, fitted image, detector, ABI, board and workload before separate admission and dispatch',
            },
        },
    }
    try:
        write_report(report)
    except (OSError, ValueError) as exc:
        print(f'{REPORT}: cannot write audit report: {exc}', file=sys.stderr)
        return 1
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
