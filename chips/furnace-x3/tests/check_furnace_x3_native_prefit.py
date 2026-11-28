#!/usr/bin/env python3
'''Collect board-free prefit evidence without invoking the managed HIL collector. Report only to stdout.'''

import hashlib
import json
from pathlib import Path, PurePosixPath


BOARD = 'fpga/board_hil.json'
BOARD_SHA = 'd260347f1bade7d9d50e0c1fcd84b1297cd9c57889aa69cde4dbd2bf45d2034a'
WORKLOAD = 'tests/Workload.cs'
WORKLOAD_SHA = '62f973763357bc63130f23fd30ccf782d4ae9018dc3729460e17df8caf61bf7b'
RPD_SHA = '3e1989dafef1cea7aaf0773eecd7e98aad34a3cfc3b1acfcc4545c2d2281c884'
PAYLOAD_SHA = '80a56abb3ec6b4e6c83cfd419184107a6d476a3141542566155ad741106efcb3'
RULING_SHA = '956f9ad6a6316df15cd14e6246651399463fbe4ecdb39ad30a86b32424b2efbf'
RESERVED = {'.vulcan', '.tooling', '.git', 'VULCAN'}

ARCHIVES = (
    ('evidence/preparation/furnace_x3_native_prefit_regression_result.json',
     'a4527d8aa8607253c683b5243b9d69ce898e211dda157eee7f239a1bb70f33ca',
     'Archived regression report; producer not identified in the report',
     ('live_native_prefit_context_status', 'attempt_28_historical_status',
      'strict_prior_publication_accepted', 'changed_rpd_payload_or_workload_rejected')),
    ('evidence/preparation/native-prefit-prospective-regression.json',
     '6ca1b2a11d778067be25531882e9a49df2a9de0b64ba9e0d1190b30000abdad1',
     'Report attributed to authenticated_runtime_host_daemon',
     ('live_native_prefit_context_status', 'live_historical_attempt_28_status', 'unit_test_command')),
    ('evidence/preparation/prospective-vs-historical-ruling-regression.json',
     '65687642a3b661786321163d3a0d8b78836fc258cc8df6f39e586211909a57d5',
     'Report attributed to authenticated_runtime_host_daemon',
     ('live_furnace_x3_prospective_prefit_passed',
      'live_furnace_x3_historical_attempt_28_status', 'unit_test_command')),
)


def inspect_file(root, checks, path, expected, producer, *, document=False):
    if path in checks:
        if checks[path]['expected_sha256'] != expected:
            checks[path]['error'] = 'Conflicting SHA-256 declarations for the same path'
        return None

    row = checks[path] = {'producer_or_declaration': producer, 'expected_sha256': expected}
    try:
        rel = PurePosixPath(path)
        if (not rel.parts or rel.is_absolute() or '..' in rel.parts
                or rel.parts[0] in RESERVED or rel.as_posix() != path):
            raise ValueError('Not a permitted project-relative input path')
        file = root
        for part in rel.parts:
            file = file / part
            if file.is_symlink():
                raise ValueError('Symbolic links are not accepted as bound inputs')
        if not file.is_file():
            raise ValueError('Missing or not a regular file')
        data = file.read_bytes()
        row['sha256'] = hashlib.sha256(data).hexdigest()
        if row['sha256'] != expected:
            raise ValueError('SHA-256 mismatch')
        return json.loads(data.decode('utf-8')) if document else None
    except (OSError, ValueError) as error:
        row['error'] = str(error)
        return None


def inspect_board_files(root, checks, board):
    # The pinned manifest, not an archived regression claim, declares these inputs.
    native = board['native_collector']
    declarations = [(native['configuration'], f'{BOARD}:native_collector.configuration')]
    declarations.extend(
        (binding, f'{BOARD}:native_collector.workload_sources.{name}')
        for name, binding in native['workload_sources'].items()
    )
    vectors = board['experiment_plan']['vectors']
    ids = [vector['id'] for vector in vectors]
    if (board['runs'] != 3 or board['expected_magic_hex'] != '0x4655524e41434558'
            or len(ids) != 12 or len(set(ids)) != 12
            or any(vector['comparison']['format'] != 'bytes' for vector in vectors)):
        checks[BOARD]['error'] = 'The admitted three-run, twelve-vector byte comparison plan changed'
    for vector in vectors:
        declarations.extend(
            (vector[field], f'{BOARD}:experiment_plan.vectors[{vector["id"]}].{field}')
            for field in ('input', 'expected', 'oracle_source')
        )
    for binding, producer in declarations:
        inspect_file(root, checks, binding['path'], binding['sha256'], producer)
    return ids


def native_cases():
    baseline = {
        'id': 'strictly_prior_baseline',
        'required_native_outcome': 'accept',
        'condition': 'Untouched bound bytes and ruling; the immutable publication digest matches the separate independent admission record and published_at < admitted_at. Revalidate the same bindings before dispatch.',
    }
    cases = [baseline]
    for asset, path, digest in (
        ('rpd', None, RPD_SHA),
        ('programming_payload', None, PAYLOAD_SHA),
        ('board_manifest', BOARD, BOARD_SHA),
        ('workload_companion', WORKLOAD, WORKLOAD_SHA),
    ):
        cases.append({
            'id': 'changed_' + asset,
            'required_native_outcome': 'reject the changed byte binding',
            'source_path': path,
            'expected_original_sha256': digest,
            'condition': 'After the native baseline passes, change only this isolated byte copy. Verify the changed hash differs, other inputs and the ruling stay at baseline, and the original stays unchanged.',
            'before_sha256': None,
            'after_sha256': None,
            'ruling_before_sha256': None,
            'ruling_after_sha256': None,
        })
    for case, condition in (
        ('missing_publication', 'Independent admission has no published receipt to bind.'),
        ('stale_publication', 'The receipt is for stale bindings or the separate admission record cites a stale reviewer/receipt digest.'),
        ('equal_time_publication', 'Publication and admission have equal authoritative timestamps.'),
        ('late_publication', 'Publication follows admission.'),
    ):
        cases.append({'id': case, 'condition': condition,
                      'required_native_outcome': 'reject publication evidence'})
    for case in cases:
        case.update(status='not_run', host_argv=None, exit_status=None, native_result=None)
    return cases


def main():
    root = Path.cwd()
    checks = {}
    claims = {}
    for path, digest, producer, fields in ARCHIVES:
        data = inspect_file(root, checks, path, digest, producer, document=True)
        if data is not None:
            claims[path] = {field: data[field] for field in fields}
    board = inspect_file(root, checks, BOARD, BOARD_SHA, 'Admitted Furnace-X3 board binding',
                         document=True)
    vector_ids = inspect_board_files(root, checks, board) if board is not None else None

    # Reserved paths below identify recorded producers or publication destinations only.
    # None is opened, treated as a staged input, or used to launch a command.
    blocked_on = {
        'native_prefit_host_interface': {
            'producer': 'Runtime authenticated host daemon',
            'declared_project_input': None,
            'missing': 'Reviewed board-free native invocation and isolated-input interface, with attributable command, exit status, and native decision/reason for every case. The archived unittest command is not that interface; the board manifest argv is managed physical HIL.',
        },
        'rpd': {
            'producer': 'run-0002 attempt-0020 native Quartus 17.1 prepared-project/v1 App2 fit',
            'recorded_archive_path': '.vulcan/engineering/run-0002/attempt-0020/gate-assets/32c59cdac65448c9-LongsPeak_Role.rpd',
            'declared_project_input': None,
            'expected_bytes': 134217728,
            'expected_sha256': RPD_SHA,
            'missing': 'Reviewed byte-bearing publication for the RPD and its native fit/source and hierarchy links',
        },
        'programming_payload': {
            'producer': 'Runtime NETSYS17 programming preparation bound to attempt-0020',
            'declared_project_input': None,
            'expected_sha256': PAYLOAD_SHA,
            'missing': 'Declared byte-bearing programming payload publication and binding to the RPD',
        },
        'reviewer_ruling': {
            'producer': 'Independent Reviewer call-0031',
            'recorded_runtime_path': '.vulcan/capability-applicability-ruling.json',
            'recorded_sha256': RULING_SHA,
            'missing': 'Reviewed access to the unchanged ruling bytes and their independent source receipt',
        },
        'immutable_publication': {
            'producer': 'Runtime',
            'specified_publication_destination': 'VULCAN/REVIEW_EVIDENCE.json',
            'missing': 'Immutable timestamped prefit receipt for this prospective campaign. Bind the run, work order, contract, ruling and source receipt, fitted sources and hierarchy, exact RPD and payload, board manifest, workload and oracles, dispatch/readback ABI, and detector version and enforced capability set.',
            'recorded_detector_sha256': '47698817202a7cb602970fb3211011c18bd72287d9cdec71b595938e5ae2d99d',
            'recorded_abi_sha256': '171feea6891689b86e781475f09f0224ee676bf82a47425fe1ed8b8ad890381b',
        },
        'independent_admission': {
            'producer': 'Independent admission record; Runtime enforces it and revalidates before dispatch',
            'declared_project_input': None,
            'missing': 'Separate record binding the receipt digest and authoritative admission timestamp, and attributable evidence of the same bindings being revalidated before dispatch',
        },
        'netsys17_host_reference': {
            'producer': 'NETSYS17 platform; declared by fpga/board_hil.json:native_collector.api_sources',
            'declared_platform_path': 'platform-inputs/netsys17/host-board-reference.json',
            'expected_sha256': 'b75bcce124d1345d4611d2b7e258a1ecb6abc9a1836ff324fb5fd7da04d95333',
            'missing': 'Declared platform reference bytes are not in the reviewed inputs',
        },
        'retained_evidence_links': {
            'producer': 'Original native check producers and Runtime retention',
            'declared_project_input': None,
            'missing': 'Attribution links for the six original settlements, attempt-0003 frozen oracle, and retained SG/CRC audit are not supplied with this collector. Do not regenerate, substitute, or replay them.',
        },
    }
    report = {
        'run': 'run-0002',
        'contract_sha256': '825b3864e395174f201dcdfb165c0f6c46d0c9072bc70b3c9f877fe222c92e51',
        'status': 'invalid_review_inputs' if any('error' in row for row in checks.values()) else 'blocked',
        'board_free_only': True,
        'execution_authority': False,
        'engineering_acceptance': False,
        'inputs': checks,
        'archived_claims_not_native_observations': claims,
        'blocked_on': blocked_on,
        'native_cases': native_cases(),
        'native_evidence_rule': 'Require the successful baseline first. For each separate case require the actual host command and exit status plus the attributed native decision; a launch failure, timeout, unit-test exit, or local hash difference is not a native rejection.',
        'coverage_to_retain': {
            'board_manifest_vector_ids': vector_ids,
            'native_settlements': 6,
            'native_settlements_replayed': 0,
            'admitted_sg_crc_audit': {'vectors': 12, 'stress_scale_vectors': 9},
            'capabilities_still_required': ['scatter_gather_dma', 'wide_beat_crc_dma'],
            'sha_padding_digest': 'Inapplicable only to the fitted image under call-0031. SoftRegs 24 and 25 return CRCs; Workload.cs hashes the staged host file, not bytes processed by a silicon SHA engine.',
        },
        'attempt_28_retained_from_admitted_spec': {
            'publication_status': 'late',
            'use': 'functional_and_restoration_only',
            'byte_exact_comparisons_passed': 36,
            'byte_exact_comparisons_total': 36,
            'mismatches': 0,
            'app1_restored_magic_hex': '0x4655524e41435831',
            'process_retirement': 'settled',
            'satisfies_admission': False,
        },
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
