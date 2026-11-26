#!/usr/bin/env python3
"""Collect static prepare evidence from the project root; do not run Tcl or Quartus."""

import argparse
import hashlib
import json
import posixpath
import re
import shlex
import stat
import sys
from itertools import zip_longest
from pathlib import Path


QSF = 'platform-inputs/longspeak/prepared/fpga/longspeak/LongsPeak_Role.qsf'
MANIFEST = 'rtl/longspeak_sources.json'
MAILBOX = 'rtl/furnace_ddr_mailbox.sv'
ROLE_SDC = 'rtl/vulcan_role.sdc'
REPORT = 'evidence/furnace_timing_inputs.json'
QSF_PRODUCER = 'Runtime: vulcan hardware select-compiler-inputs'
SCAFFOLD_PRODUCER = 'LongsPeak platform scaffold'
DESIGNER = 'Designer'

# Review order is independent of the order read from either input.
CLOSURE = {
    'rtl/furnace_crc_linear.sv': '94726ea2ab32fc9e5491d02e73277141ff3eb19514b9562e4d26cb715c4c1fa3',
    'rtl/furnace_crc_beat_pipeline.sv': 'f3befc035ae51dfc3394f0c21ef42a316247c18745e0c96354a1013565f5cf64',
    'rtl/furnace_crc_packet_accumulator.sv': 'e238e1cd0a5b061d2c9257e76a8186edb66d2e07431cb047b10f0156c2e8fc10',
    'rtl/furnace_crc_tail_pipeline.sv': '455a6aca16c12607059278430f8530af475abd88701ea30daed687fd2b6b1928',
    'rtl/furnace_crc_output_stage.sv': '4e0c2ea87836334980aa9d1f4016c130109b244f713d0be46f33d95b35b83072',
    'rtl/furnace_x1_top.sv': 'ced7d983f00cf55d4d280b1527d2d63ba93bfc3256de5c025726ed09d499bf63',
    'rtl/furnace_core_access.sv': '264803e462b346f9c5f2327ad081c86cb916a7ca49b56e9dff820af4a64d98bb',
    'rtl/furnace_dma32.sv': 'b37f387ef682541db39cb9d1954f53880a615d5ac1ffe5bb99d40dd9a5cdf7e7',
    MAILBOX: '923efbe1b82c986e23b3fdb3a8b7a5e81ad70297e3d4f70bc2254214c0d57a1d',
    'rtl/vulcan_role.sv': '0e93928e59eec1746d689dc0b39d194b490ce065f47bf902c07774d66cda019e',
    ROLE_SDC: '5f7c3ac0f81bc4f060d1c852763d8368e57e8fc1bc5195f1d40b16d43ef44229',
}
SCAFFOLD = {
    'fpga/longspeak/LongsPeak_Role.qpf': 'a2b0c3613cbdb8be7b7d2cf2cecada165b8d113bad2247eb8bd2a9782ca81712',
    'fpga/longspeak/SoftShell.sv': '95ebb76c8cb62db3ab2781792b72f95812ce2c2a16e3218fb9f4f7d06b9da3a6',
    'fpga/longspeak/longspeak_dma_cdc.sv': '3a93594fd16d298257c26cd4b69077c52343f1d1767a86924fe69f71111bffc0',
    'fpga/longspeak/make_rpd.cof': '8e3dc3178986b4d6d3dbaabb646edb9aeb2dbd90b4981f9c2ac7ea0f9fa6933b',
}
BEDROCK_SDCS = (
    'shell.sdc',
    'Boards/LongsPeak/board.sdc',
    'Boards/LongsPeak/MacPhy4x12_89G.sdc',
    'Boards/LongsPeak/MacPhy2x25G.sdc',
    'Boards/LongsPeak/fix_clock_uncertainty_fPLL.sdc',
)
OVERLAY_SDC = '../platform-overlay/platform-shell-async-io.sdc'


def project_path(name):
    path = Path(name)
    if path.is_absolute() or '..' in path.parts or set(path.parts) & {'.vulcan', '.tooling', '.git', 'VULCAN'}:
        raise ValueError('not an allowed project-relative path')
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError('symlinked paths are not accepted')
    return path


def read_bound(name, producer, digest, report):
    entry = {'path': name, 'producer': producer, 'reviewed_sha256': digest}
    report['inputs'].append(entry)
    try:
        path = project_path(name)
        if not stat.S_ISREG(path.stat().st_mode):
            raise ValueError('not a regular file')
        data = path.read_bytes()
    except FileNotFoundError:
        entry['status'] = 'missing'
        if name == QSF:
            report['blockers'].append({
                'check': 'sealed_qsf_binding', 'producer': producer,
                'path': name, 'reason': 'The sealed QSF publication is missing.',
            })
        else:
            report['errors'].append(f'{name}: missing input from {producer}')
        return None
    except (OSError, ValueError) as exc:
        entry['status'] = 'unreadable'
        detail = exc.strerror if isinstance(exc, OSError) else str(exc)
        report['errors'].append(f'{name}: {detail}')
        return None
    entry['sha256'] = hashlib.sha256(data).hexdigest()
    if entry['sha256'] != digest:
        entry['status'] = 'hash_mismatch'
        report['errors'].append(f'{name}: SHA-256 does not match the reviewed input')
    else:
        entry['status'] = 'bound'
    return data


def decode(data, name, errors):
    if data is None:
        return None
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError as exc:
        errors.append(f'{name}: invalid UTF-8 at byte {exc.start}')
        return None


def check_manifest(text, errors):
    try:
        manifest = json.loads(text)
    except json.JSONDecodeError as exc:
        errors.append(f'{MANIFEST}:{exc.lineno}: {exc.msg}')
        return
    if manifest != {'schema': 'vulcan-longspeak-sources/v1', 'sources': list(CLOSURE)}:
        errors.append(f'{MANIFEST}: expected the complete reviewed ordered Designer closure')


def check_qsf(text, report):
    errors = report['errors']
    assignments = []
    for number, line in enumerate(text.splitlines(), 1):
        head = line.split(None, 1)
        if not head or head[0] != 'set_global_assignment':
            continue
        try:
            words = shlex.split(line)
        except ValueError as exc:
            errors.append(f'{QSF}:{number}: {exc}')
            continue
        if len(words) < 4 or words[1] != '-name':
            errors.append(f'{QSF}:{number}: unsupported global assignment syntax')
            continue
        assignments.append((number, words[2], words[3], tuple(words[4:])))

    for setting, expected in (
        ('FAMILY', 'Arria 10'), ('DEVICE', '10AX115N3F40E2SG'),
        ('TOP_LEVEL_ENTITY', 'Shell'), ('TIMEQUEST_MULTICORNER_ANALYSIS', 'ON'),
    ):
        if [(value, tail) for _, kind, value, tail in assignments if kind == setting] != [(expected, ())]:
            errors.append(f'{QSF}: expected exactly one unqualified {setting} assignment of {expected}')
    if [(value, tail) for _, kind, value, tail in assignments
            if kind == 'VERILOG_MACRO' and value.split('=', 1)[0] == 'USE_ECC_DDR'] != [('USE_ECC_DDR=1', ())]:
        errors.append(f'{QSF}: expected exactly one unqualified USE_ECC_DDR=1 definition')

    for name in ('longspeak_dma_cdc.sv', 'SoftShell.sv'):
        actual = [(kind, value, tail) for _, kind, value, tail in assignments
                  if kind.endswith('_FILE') and posixpath.basename(value) == name]
        if actual != [('SYSTEMVERILOG_FILE', name, ())]:
            errors.append(f'{QSF}: expected the platform scaffold binding fpga/longspeak/{name}')

    # Interpret QSF selectors in the compiler layout, not as readable copies in a staging tree.
    leaves = {posixpath.basename(path) for path in CLOSURE}
    role_rows = []
    platform_sdcs = []
    for number, kind, value, tail in assignments:
        logical = posixpath.normpath(posixpath.join('fpga/longspeak', value))
        if kind.endswith('_FILE') and (logical.startswith('rtl/') or posixpath.basename(value) in leaves):
            role_rows.append((kind, value, tail))
        elif kind == 'SDC_FILE':
            _, marker, suffix = value.rpartition('/bedrock_2_1/')
            if not tail and value == OVERLAY_SDC:
                platform_sdcs.append(OVERLAY_SDC)
            elif not tail and value.startswith('/') and marker and suffix in BEDROCK_SDCS:
                platform_sdcs.append(suffix)
            else:
                errors.append(f'{QSF}:{number}: unreviewed platform SDC assignment')

    expected_rows = [('SDC_FILE' if path == ROLE_SDC else 'SYSTEMVERILOG_FILE', '../../' + path, ())
                     for path in CLOSURE]
    for index, (expected, actual) in enumerate(zip_longest(expected_rows, role_rows), 1):
        if expected != actual:
            wanted = f'{expected[0]} {expected[1]}' if expected else 'end of closure'
            errors.append(f'{QSF}: Designer assignment {index}: expected {wanted} without qualifiers')
            break
    else:
        report['qsf_ordered_designer_sources'] = list(CLOSURE)
    if platform_sdcs != [*BEDROCK_SDCS, OVERLAY_SDC]:
        errors.append(f'{QSF}: directly assigned platform SDCs do not match the review')


def check_mailbox(text, errors):
    code = ' '.join(re.sub(r'//[^\n]*|/\*.*?\*/', '', text, flags=re.S).split())
    required = {
        'staged DDR command capture': (
            'else if (request_sync[1]) ddr_state <= D_CAPTURE;',
            'wire take_command = destination_available && ddr_state == D_CAPTURE && request_sync[1];',
            'if (take_command) {write_q, amm_address, amm_writedata, mask_q} <= command_q;',
            'D_CAPTURE: if (take_command) ddr_state <= D_COMMAND;',
        ),
        'registered DDR return bundle': (
            'if (!ddr_hold && read_complete) response_q <= amm_readdata;',
            'if (source_state == S_WAIT && available && acknowledge_sync[1]) read_data <= response_q;',
        ),
    }
    for check, fragments in required.items():
        if any(fragment not in code for fragment in fragments):
            errors.append(f'{MAILBOX}: missing reviewed {check}')


def expected_role_policy():
    scope = '*furnace_ddr_mailbox:ddr_mailbox|'
    synchronizers = (
        ('request_q', 'request_sync'),
        ('acknowledge_q', 'acknowledge_sync'),
        ('destination_idle_q', 'idle_sync'),
        ('destination_available_q', 'available_sync'),
        ('source_reset_q', 'source_reset_sync'),
        ('source_reset_ack_q', 'source_reset_ack_sync'),
        ('destination_reset_q', 'destination_reset_sync'),
        ('destination_reset_ack_q', 'destination_reset_ack_sync'),
    )
    bundles = (
        ('furnace_ddr_cmd_from', 'furnace_ddr_cmd_to', '9.500'),
        ('furnace_ddr_rsp_from', 'furnace_ddr_rsp_to', '6.000'),
    )
    return [
        f'set furnace_ddr_scope {{{scope}}}',
        'foreach {furnace_launch furnace_capture} {',
        *[f'{launch} {capture}' for launch, capture in synchronizers],
        '} {',
        'set furnace_from [get_keepers "$furnace_ddr_scope$furnace_launch"]',
        r'set furnace_to [get_keepers "$furnace_ddr_scope$furnace_capture\[0\]"]',
        'if {[get_collection_size $furnace_from] != 1 || [get_collection_size $furnace_to] != 1} {',
        'error "Furnace DDR mailbox synchronizer endpoints do not match $furnace_launch -> $furnace_capture"',
        '}',
        'set_false_path -from $furnace_from -to $furnace_to',
        '}',
        f'set furnace_amm_ready [get_keepers {{{scope}amm_ready_sync[0]}}]',
        'if {[get_collection_size $furnace_amm_ready] != 1} {',
        'error "Furnace DDR ready synchronizer is missing"',
        '}',
        'set_false_path -to $furnace_amm_ready',
        'set furnace_ddr_reset_pins [get_pins -compatibility_mode -nocase -nowarn {',
        *[f'{scope}ddr_release[*]|{pin}' for pin in ('clrn', 'prn')],
        '}]',
        'if {[get_collection_size $furnace_ddr_reset_pins] > 0} {',
        'set_false_path -to $furnace_ddr_reset_pins',
        '}',
        f'set furnace_ddr_cmd_from [get_keepers {{{scope}command_q[*]}}]',
        'set furnace_ddr_cmd_to [get_keepers {',
        *[scope + node for node in ('write_q', 'amm_address[*]', 'amm_writedata[*]', 'mask_q[*]')],
        '}]',
        f'set furnace_ddr_rsp_from [get_keepers {{{scope}response_q[*]}}]',
        f'set furnace_ddr_rsp_to [get_keepers {{{scope}read_data[*]}}]',
        'foreach {furnace_from furnace_to furnace_delay} [list '
        + ' '.join(f'${launch} ${capture} {limit}' for launch, capture, limit in bundles) + '] {',
        'if {[get_collection_size $furnace_from] == 0 || [get_collection_size $furnace_to] == 0} {',
        'error "Furnace DDR mailbox bundled-data endpoints do not match RTL"',
        '}',
        'set_max_delay -from $furnace_from -to $furnace_to $furnace_delay',
        'set_false_path -hold -from $furnace_from -to $furnace_to',
        '}',
        'unset furnace_ddr_scope furnace_launch furnace_capture furnace_amm_ready furnace_ddr_reset_pins '
        'furnace_ddr_cmd_from furnace_ddr_cmd_to furnace_ddr_rsp_from furnace_ddr_rsp_to '
        'furnace_from furnace_to furnace_delay',
    ]


def check_role_sdc(text, report):
    # Match the entire reviewed policy; merely finding max delays would miss overriding cuts.
    joined = text.replace('\\' + '\n', ' ')
    policy = [' '.join(line.split()) for line in joined.splitlines()
              if line.strip() and not line.lstrip().startswith('#')]
    for index, (expected, actual) in enumerate(zip_longest(expected_role_policy(), policy), 1):
        if actual != expected:
            report['errors'].append(
                f'{ROLE_SDC}: unreviewed timing policy at significant line {index}; '
                f'expected {expected or "end of policy"}. DDR bundle exceptions must be hold-only.'
            )
            return
    report['role_sdc_policy'] = {
        'command_setup_max_ns': 9.5, 'return_setup_max_ns': 6.0,
        'bundle_false_paths': 'hold-only',
    }


def platform_constraint_blockers():
    # No project-relative publication of these constraint bytes was supplied for review.
    selectors = [('Bedrock 2.1 platform settings export', name, 'Bedrock 2.1 install root')
                 for name in BEDROCK_SDCS]
    selectors.append((QSF_PRODUCER + ' (platform overlay)', OVERLAY_SDC, 'QSF compiler directory'))
    return [{
        'check': 'platform_sdc_does_not_cut_furnace_ddr_setup',
        'producer': producer, 'qsf_path': QSF, 'selector': selector, 'selector_base': base,
        'reason': 'No reviewed project-relative publication is declared for this platform SDC.',
    } for producer, selector, base in selectors]


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    report = {
        'schema': 'furnace-timing-inputs/v1',
        'run': 'run-0002',
        'contract_sha256': '30ce05bf36d09f87420e1c007b8439dab2c96cd07d781df37ff2193786c2fccd',
        'scope': 'Static prepare inputs only; no generated-IP timing, fitted STA, Build admission or HIL.',
        'inputs': [], 'errors': [], 'blockers': platform_constraint_blockers(),
    }
    qsf = read_bound(QSF, QSF_PRODUCER, 'b75ba3ba5e1dc1794c428c3994e58d53b2e033061d70309af1e4262f193389a8', report)
    manifest = read_bound(MANIFEST, DESIGNER, 'ca94494c0d6fa47c27cdbf3cf0353fe685a4010215a520f6e4b59441fd764011', report)
    sources = {path: read_bound(path, DESIGNER, digest, report) for path, digest in CLOSURE.items()}
    for path, digest in SCAFFOLD.items():
        read_bound(path, SCAFFOLD_PRODUCER, digest, report)

    errors = report['errors']
    for path, data, check, evidence in (
        (MANIFEST, manifest, check_manifest, errors),
        (QSF, qsf, check_qsf, report),
        (MAILBOX, sources[MAILBOX], check_mailbox, errors),
        (ROLE_SDC, sources[ROLE_SDC], check_role_sdc, report),
    ):
        text = decode(data, path, errors)
        if text is not None:
            check(text, evidence)

    report['status'] = 'fail' if errors else 'blocked' if report['blockers'] else 'pass'
    try:
        output = project_path(REPORT)
        output.parent.mkdir(exist_ok=True)
        if output.exists() and not output.is_file():
            raise ValueError('report destination is not a regular file')
        output.write_text(json.dumps(report, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    except (OSError, ValueError) as exc:
        detail = exc.strerror if isinstance(exc, OSError) else str(exc)
        print(f'{REPORT}: {detail}', file=sys.stderr)
        return 1
    return 0 if report['status'] == 'pass' else 1


if __name__ == '__main__':
    sys.exit(main())
