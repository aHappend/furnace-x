"""Both-width Furnace stream scoreboard and executable mutation controls."""

import argparse
import json
from pathlib import Path
import random
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from reference import (ROOT, SOURCES, attempt_logs, generated, hashes, packet_beats, phase_text, prefix, require,
                       result, rtl_sources, sha, simulate, write_report)


ORACLE_FIELDS = {"pattern_le": 64, "length_bytes": 8, "check_enable": 2,
                 "expected_crc32c": 32, "expected_crc64_nvme": 64}
RESULT_FIELDS = {"crc32c": 32, "crc64_nvme": 64, "mismatch": 2, "protocol_error": 1}
REPEAT_WORDS = ((255, 0, 3), (128, 1, 1), (16909060, 9, 2), (72623859790382856, 64, 0),
                (9223372036854776063, 65, 3), (18446744073709551615, 129, 3))
MUTANTS = {
    "recurrence": ("rtl/furnace_crc_packet_accumulator.sv",
                   ".WIDTH(32), .POLYNOMIAL(32'h82f63b78)",
                   ".WIDTH(32), .POLYNOMIAL(32'h82f63b79)", {"CRC32C"}),
    "tail": ("rtl/furnace_x1_top.sv", "count_missing(s_axis_tkeep),",
             "7'd0,", {"CRC32C", "CRC64_NVME"}),
    "packet_association": ("rtl/furnace_crc_packet_accumulator.sv",
                           "selected_expected32 = packet_open ? packet_expected32 :",
                           "selected_expected32 =", {"MISMATCH"}),
}


def oracle_patterns(path):
    oracle = json.loads(path.read_bytes())
    require(oracle["schema"] == "vulcan-black-box-vectors/v1" and isinstance(oracle["cases"], dict)
            and len(oracle["cases"]) == 6, "Expected six cases in the frozen black-box oracle")

    def signals(row, fields):
        require(set(row) == set(fields) and all(type(row[k]) is int and 0 <= row[k] < 2**bits
                                               for k, bits in fields.items()), "Invalid unsigned oracle patterns")
        return tuple(row[k] for k in fields)

    cases = []
    for label, item in oracle["cases"].items():
        word, size, enable, e32, e64 = signals(item["inputs"], ORACLE_FIELDS)
        require(size <= 4, f"Unexpected oracle packet size: {label}")
        cases.append((f"oracle:{label}", word.to_bytes(8, "little")[:size], (enable, e32, e64),
                      signals(item["expected"], RESULT_FIELDS)))
    return cases


def stimulus(width, oracle):
    lanes = width // 8
    phases = [[] for _ in range(3)]
    labels = [[] for _ in phases]
    tails = set()

    def add(phase, name, data, config=None, expected=None, *, zero_end=False, keeps=None):
        serial32, serial64, _, _ = result(data, 0, 0, 0)
        if config is None:
            config = (3, serial32, serial64)
        if expected is None:
            expected = result(data, *config)
        beats = packet_beats(data, lanes, empty_terminator=zero_end, salt=len(labels[phase]) + 3)
        if keeps is not None:
            beats = [(raw, keep, last) for (raw, _, last), keep in zip(beats, keeps, strict=True)]
            expected = (0, 0, 0, 1)
        elif phase == 1:
            tails.add(beats[-1][1].bit_count())
        packet = len(labels[phase])
        labels[phase].append(name)
        for i, (raw, keep, last) in enumerate(beats):
            # Changing both enables and expected CRCs must not alter the accepted first-beat config.
            enable, exp32, exp64 = config if not i else (config[0] ^ 2, config[1] ^ 1, config[2] ^ 1)
            values = (packet, int.from_bytes(raw, "little"), keep, int(last), enable, exp32, exp64, *expected)
            phases[phase].append(" ".join(f"{value:x}" for value in values))

    for args in oracle:
        add(0, *args)
        add(1, *args)
    add(0, "back_to_back_config_snapshot", generated(3 * lanes + 1, 41))
    add(0, "post_multibeat_association", generated(lanes, 99), (1, 0, 0))
    for i, (word, size, enable) in enumerate(REPEAT_WORDS):
        add(1, f"retained_word_{i}", bytes(word.to_bytes(8, "little")[b % 8] for b in range(size)),
            (enable, 0, 0))
    for n in range(lanes + 1):
        add(1, f"tail_{n}", generated(2 * lanes + n, n + 21), zero_end=(n == 0))
    add(1, "ascii_known_answer", b"123456789", (3, 0xE3069283, 0xAE8B14860A799888),
        (0xE3069283, 0xAE8B14860A799888, 0, 0))
    flip_base = generated(3 * lanes + 7, 37)
    flip_config = (3, *result(flip_base, 0, 0, 0)[:2])
    for index, bit in ((0, 0), (lanes - 1, 7), (lanes, 3), (len(flip_base) - 1, 6)):
        data = bytearray(flip_base)
        data[index] ^= 1 << bit
        add(1, f"flip_{index}_{bit}", data, flip_config)
    add(1, "malformed_nonfinal", generated(lanes + 4, 33), keeps=[prefix(lanes - 1), 0xF])
    add(1, "recovery_after_nonfinal", generated(lanes + 3, 31))
    add(1, "malformed_final_hole", generated(4, 35), keeps=[0xB])
    add(1, "recovery_after_final", generated(2, 34))
    add(1, "malformed_zero_keep_nonfinal", generated(lanes + 1, 36), keeps=[0, 1])
    add(1, "recovery_after_zero_keep", b"")
    rng = random.Random(0x465831)
    for i in range(45):
        data = rng.randbytes(rng.randrange(1, 9 * lanes + 1))
        c32, c64, _, _ = result(data, 0, 0, 0)
        add(1, f"seeded_{i}", data, (i % 4, c32 ^ (i % 2), c64 ^ ((i // 2) % 2)))
    add(1, "long_multibeat", generated(4099, 117))
    add(2, "first_after_reset", b"fresh")
    add(2, "second_after_reset", generated(lanes + 3, 109), (3, 0, 0))
    require(tails == set(range(lanes + 1)), f"Missing tail lengths for width {width}")
    return ({f"vectors_{i}.txt": "\n".join(rows) + "\n" for i, rows in enumerate(phases)},
            labels, [len(rows) for rows in phases], sorted(tails))


CORE_TB = r"""
`timescale 1ns/1ps
module furnace_behavior;
    localparam int W = `TEST_WIDTH;
    localparam int L = (W < 8) ? 1 : W/8;
    bit clk = 0, rst_n = 0;
    always #5 clk = !clk;
    logic [W-1:0] s_data, m_data;
    logic [L-1:0] s_keep, m_keep;
    logic s_valid, s_ready, s_last, p_valid, p_ready, p_last, c_valid, c_ready, error;
    logic [1:0] enable, mismatch;
    logic [31:0] e32, c32;
    logic [63:0] e64, c64;
    furnace_x1_top #(.DATA_WIDTH(W)) dut (
        .clk(clk), .rst_n(rst_n), .s_axis_tdata(s_data), .s_axis_tkeep(s_keep),
        .s_axis_tvalid(s_valid), .s_axis_tready(s_ready), .s_axis_tlast(s_last),
        .s_check_enable(enable), .s_expected_crc32c(e32), .s_expected_crc64_nvme(e64),
        .m_axis_tdata(m_data), .m_axis_tkeep(m_keep), .m_axis_tvalid(p_valid),
        .m_axis_tready(p_ready), .m_axis_tlast(p_last), .m_crc_valid(c_valid),
        .m_crc_ready(c_ready), .m_crc32c(c32), .m_crc64_nvme(c64),
        .m_crc_mismatch(mismatch), .m_crc_protocol_error(error)
    );
    typedef struct packed {
        int packet;
        logic [W-1:0] data;
        logic [L-1:0] keep;
        bit last;
        logic [1:0] enable;
        logic [31:0] e32;
        logic [63:0] e64;
        logic [31:0] c32;
        logic [63:0] c64;
        logic [1:0] mismatch;
        bit error;
    } row_t;
    row_t rows[4096];
    int arrivals[4096], finals[4096];

    task automatic fail(input string id, input int phase, packet, cycle);
        $fatal(1, "FURNACE_ASSERT %s width=%0d phase=%0d packet=%0d edge=%0d", id, W, phase, packet, cycle);
    endtask

    task automatic run_phase(input int phase);
        int fd, parsed, count, packets, sent, payloads, results, stalled_payload, stalled_result, held_input;
        int payload_only, result_only, independent_stall, cycle, cycle_limit;
        bit blocked_p, blocked_c, blocked_s, expected_p, expected_c;
        logic [W+L:0] held_p;
        logic [98:0] held_c;
        row_t r;
        int packet;
        logic [W-1:0] scan_data;
        logic [L-1:0] scan_keep;
        logic scan_last, scan_error;
        logic [1:0] scan_enable, scan_mismatch;
        logic [31:0] scan_e32, scan_c32;
        logic [63:0] scan_e64, scan_c64;
        fd = $fopen($sformatf("vectors_%0d.txt", phase), "r");
        if (!fd) fail("VECTOR_OPEN", phase, -1, 0);
        count = 0;
        packets = 0;
        parsed = 11;
        while (parsed == 11) begin
            parsed = $fscanf(fd, "%h %h %h %h %h %h %h %h %h %h %h\n", packet, scan_data, scan_keep,
                             scan_last, scan_enable, scan_e32, scan_e64, scan_c32, scan_c64,
                             scan_mismatch, scan_error);
            r = {packet, scan_data, scan_keep, scan_last, scan_enable, scan_e32, scan_e64,
                 scan_c32, scan_c64, scan_mismatch, scan_error};
            if (parsed == 11) begin
                if (count >= 4096) fail("VECTOR_SIZE", phase, r.packet, count);
                rows[count] = r;
                if (r.last) begin
                    if (r.packet != packets) fail("VECTOR_ORDER", phase, r.packet, count);
                    finals[packets++] = count;
                end
                count++;
            end else if (!$feof(fd) || parsed > 0) fail("VECTOR_FORMAT", phase, r.packet, count);
        end
        $fclose(fd);
        if (!count || !packets || !rows[count-1].last) fail("VECTOR_EMPTY", phase, -1, 0);
        sent = 0;
        payloads = 0;
        results = 0;
        stalled_payload = 0;
        stalled_result = 0;
        held_input = 0;
        payload_only = 0;
        result_only = 0;
        independent_stall = 0;
        blocked_p = 0;
        blocked_c = 0;
        blocked_s = 0;
        cycle_limit = 16 * count + 200;
        for (cycle = 0; cycle < cycle_limit; cycle++) begin
            @(negedge clk);
            p_ready = phase != 1 || ((cycle % 23) >= 7 && (cycle % 5) != 0);
            c_ready = phase != 1 || ((cycle % 19) < 11 && (cycle % 7) != 3);
            s_valid = sent < count && (phase != 1 || blocked_s || (cycle % 11) != 4);
            r = rows[sent < count ? sent : 0];
            {s_data, s_keep, s_last, enable, e32, e64} = {r.data, r.keep, r.last, r.enable, r.e32, r.e64};
            @(posedge clk);
            if (phase == 0 && s_valid && !s_ready) fail("INITIATION_INTERVAL", phase, sent, cycle);
            if (blocked_p && (!p_valid || {m_data, m_keep, p_last} !== held_p))
                fail("PAYLOAD_STABILITY", phase, payloads, cycle);
            if (blocked_c && (!c_valid || {c32, c64, mismatch, error} !== held_c))
                fail("RESULT_STABILITY", phase, results, cycle);
            blocked_p = p_valid && !p_ready;
            blocked_c = c_valid && !c_ready;
            blocked_s = s_valid && !s_ready;
            held_p = {m_data, m_keep, p_last};
            held_c = {c32, c64, mismatch, error};
            stalled_payload += int'(blocked_p);
            stalled_result += int'(blocked_c);
            held_input += int'(blocked_s);
            independent_stall += int'(p_valid && c_valid && (p_ready != c_ready));
            if (s_valid && s_ready) begin
                arrivals[sent] = cycle;
                sent++;
            end
            if (p_valid && p_ready) begin
                if (payloads >= sent) fail("UNEXPECTED_PAYLOAD", phase, payloads, cycle);
                r = rows[payloads];
                if ({m_data, m_keep, p_last} !== {r.data, r.keep, r.last})
                    fail("PAYLOAD", phase, r.packet, cycle);
                if (phase == 0 && cycle != arrivals[payloads] + 16)
                    fail("PAYLOAD_TRANSFER_LATENCY", phase, r.packet, cycle);
                payload_only += int'(!c_valid || !c_ready);
                payloads++;
            end
            if (c_valid && c_ready) begin
                if (results >= packets || finals[results] >= sent)
                    fail("UNEXPECTED_RESULT", phase, results, cycle);
                r = rows[finals[results]];
                if (error !== r.error) fail("PROTOCOL_ERROR", phase, r.packet, cycle);
                if (!r.error && c32 !== r.c32) fail("CRC32C", phase, r.packet, cycle);
                if (!r.error && c64 !== r.c64) fail("CRC64_NVME", phase, r.packet, cycle);
                if (mismatch !== r.mismatch) fail("MISMATCH", phase, r.packet, cycle);
                if (phase == 0 && cycle != arrivals[finals[results]] + 16)
                    fail("RESULT_TRANSFER_LATENCY", phase, r.packet, cycle);
                result_only += int'(!p_valid || !p_ready);
                results++;
            end
            #1;
            if (phase == 0) begin
                expected_p = payloads < sent && arrivals[payloads] + 15 == cycle;
                expected_c = results < packets && finals[results] < sent &&
                             arrivals[finals[results]] + 15 == cycle;
                if (p_valid !== expected_p) fail("PAYLOAD_VISIBLE_LATENCY", phase, payloads, cycle);
                if (c_valid !== expected_c) fail("RESULT_VISIBLE_LATENCY", phase, results, cycle);
            end
            if (sent == count && payloads == count && results == packets &&
                cycle >= arrivals[count-1] + 45) break;
        end
        if (sent != count || payloads != count || results != packets)
            fail("DRAIN_COUNTS", phase, results, cycle);
        if (phase == 1 && (!stalled_payload || !stalled_result || !held_input ||
                           !independent_stall || !payload_only || !result_only))
            fail("STALL_COVERAGE", phase, results, cycle);
        $display("COVER phase=%0d payloads=%0d results=%0d payload_stalls=%0d result_stalls=%0d input_stalls=%0d independent_stalls=%0d",
                 phase, payloads, results, stalled_payload, stalled_result, held_input, independent_stall);
    endtask

    task automatic reset_occupied;
        int accepted;
        @(negedge clk);
        accepted = 0;
        p_ready = 0;
        c_ready = 0;
        s_valid = 1;
        s_data = '1;
        s_keep = '1;
        s_last = 1;
        enable = 0;
        repeat (22) begin
            @(posedge clk);
            accepted += int'(s_ready);
        end
        if (!p_valid || !c_valid || accepted < 2) fail("RESET_NOT_OCCUPIED", 2, -1, accepted);
        @(negedge clk);
        rst_n = 0;
        s_valid = 0;
        #1;
        if (p_valid || c_valid || s_ready) fail("RESET_INTERFACE", 2, -1, 0);
        repeat (3) @(negedge clk);
        {p_ready, c_ready, rst_n} = 3'b111;
        repeat (22) begin
            @(posedge clk);
            if (p_valid || c_valid) fail("RESET_REPLAY", 2, -1, accepted);
        end
        $display("RESET_COVER aborted_inputs=%0d both_output_channels=1", accepted);
    endtask

    initial begin
        repeat (3) @(negedge clk);
        rst_n = 1;
        run_phase(0);
        run_phase(1);
        reset_occupied();
        run_phase(2);
        $display("FURNACE_BEHAVIOR_PASS width=%0d", W);
        $finish;
    end
endmodule
"""

ILLEGAL_TB = """
module furnace_illegal;
    furnace_x1_top #(.DATA_WIDTH(`TEST_WIDTH)) dut ();
    initial begin #1; $fatal(1, "illegal DUT parameter was not rejected"); end
endmodule
"""


def run_width(width, cases, base, *, mutation=None):
    sources = [SOURCES, *rtl_sources()]
    vectors, labels, counts, tails = stimulus(width, cases)
    edits = {}
    if mutation:
        name, old, new, assertions = MUTANTS[mutation]
        edits[name] = (old, new)
    sim = simulate("furnace_behavior", sources, {"behavior.sv": CORE_TB, **vectors},
                   base / f"{mutation or 'nominal'}-{width}", defines=[f"TEST_WIDTH={width}"],
                   substitutions=edits)
    stdout = phase_text(sim, "run")
    run = sim["phases"].get("run", {}).get("result", {})
    record = {"width": width, "simulation": sim, "case_ids": labels, "mutation": mutation}
    if mutation:
        witness = re.search(r"FURNACE_ASSERT (\w+) width=(\d+) phase=(\d+) packet=(\d+) edge=(\d+)", stdout)
        require(sim["runner_exit"] == 1 and run.get("exit_code") not in (0, None)
                and run.get("cause") != "timeout" and run.get("process_scope_settled") is True
                and witness is not None and witness[1] in assertions and int(witness[2]) == width,
                f"{mutation} at {width} did not fail a named functional assertion: {sim['log_directory']}")
        record["caught_by"] = {"assertion": witness[1], "case": labels[int(witness[3])][int(witness[4])],
                               "edge": int(witness[5]), "source": name, "original": old, "mutation": new}
    else:
        require(sim["runner_exit"] == 0 and f"FURNACE_BEHAVIOR_PASS width={width}" in stdout,
                f"Behavior failed at {width}: {sim['log_directory']}")
        coverage = [list(map(int, row)) for row in re.findall(
            r"COVER phase=(\d+) payloads=(\d+) results=(\d+) payload_stalls=(\d+) "
            r"result_stalls=(\d+) input_stalls=(\d+) independent_stalls=(\d+)", stdout)]
        require([row[:3] for row in coverage] == [[i, counts[i], len(labels[i])] for i in range(3)]
                and "RESET_COVER" in stdout, f"Incomplete observed coverage at {width}")
        keys = ("phase", "payloads", "results", "payload_stalls", "result_stalls", "input_stalls",
                "independent_stalls")
        record.update(coverage=[dict(zip(keys, row, strict=True)) for row in coverage],
                      mismatch_count=0, compared_final_tail_counts=tails,
                      latency={"post_accept_valid_cycles": 15, "earliest_transfer_cycles": 16, "ii": 1})
    return record


def illegal(width, base):
    sim = simulate("furnace_illegal", [SOURCES, *rtl_sources()], {"illegal.sv": ILLEGAL_TB},
                   base / f"illegal-{width}", defines=[f"TEST_WIDTH={width}"])
    run = sim["phases"].get("run", {}).get("result", {})
    require(sim["runner_exit"] == 1 and run.get("process_scope_settled") is True
            and run.get("cause") != "timeout"
            and "PARAMETER ERROR: DATA_WIDTH must be 64 or 512" in phase_text(sim, "run"),
            f"Missing DUT illegal-width diagnostic for {width}: {sim['log_directory']}")
    return {"width": width, "simulation": sim}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--mode", choices=("behavior", "defects"), required=True)
    parser.add_argument("--golden", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    require(not args.report.exists(), f"Report already exists: {args.report}")
    golden_hash = sha(args.golden)
    cases = oracle_patterns(args.golden)
    base = attempt_logs(args.report)
    records = [run_width(w, cases, base, mutation=m)
               for w in (64, 512) for m in ((None,) if args.mode == "behavior" else MUTANTS)]
    illegal_widths = [illegal(w, base) for w in (0, 128)] if args.mode == "behavior" else []
    require(golden_hash == sha(args.golden), "Frozen oracle changed while simulating")
    write_report(args.report, {"schema": "furnace-stream-verification/v1", "status": "passed",
                              "mode": args.mode, "results": records, "illegal_widths": illegal_widths,
                              "sources": hashes([Path(__file__).relative_to(ROOT), "tests/reference.py"]),
                              "golden": {"path": str(args.golden), "sha256": golden_hash,
                                         "stimulus_case_ids": [case[0] for case in cases]}})
    print(f"{args.mode}: {len(records)} both-width simulation records; {args.report}")


if __name__ == "__main__":
    main()
