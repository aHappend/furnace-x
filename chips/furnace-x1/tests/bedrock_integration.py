"""Verify Furnace through the real ECC LongsPeak SoftShell and native port models."""

import argparse
from pathlib import Path
import re
import shutil
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from reference import (ROOT, SOURCES, attempt_logs, generated, hashes, phase_text, require, result, rtl_sources, sha,
                       simulate, write_report)


PLATFORM = ("fpga/longspeak/Types/ShellTypes.sv", "fpga/longspeak/longspeak_dma_cdc.sv",
            "fpga/longspeak/SoftShell.sv")
VENDOR = ("altera_mf.v",)
JOBS = (
    # length, salt, snapshot/busy test, coincident DDR valid, readback perturbation, VCD
    (0, 3, 0, 0, 0, 0), (9, 7, 1, 0, 0, 0), (63, 23, 0, 1, 0, 0),
    (64, 51, 0, 0, 0, 0), (65, 81, 0, 1, 0, 0), (129, 83, 0, 0, 1, 1),
    (257, 17, 0, 1, 0, 1), (4096, 27, 0, 0, 0, 0), (8193, 91, 0, 1, 0, 0),
)
RECOVERY = ((9, 103), (65, 107), (129, 131), (63, 137))


INTEGRATION_TB = r"""
`timescale 1ns/1ps
module furnace_softshell_test;
    bit clk = 0, dclk = 0, pclk = 0;
    always #5 clk = !clk;
    always #7 dclk = !dclk;
    always #9 pclk = !pclk;
    bit reset = 1, drst = 1, prst = 1;
    bit reg_read, reg_write, b_read;
    bit [17:0] reg_addr;
    bit [63:0] reg_wdata;
    wire [63:0] reg_rdata, b_data;
    wire reg_valid, b_valid;
    wire [31:0] role_id, role_version, role_status;
    wire d_read, d_write, d_ready, d_valid;
    wire [25:0] d_addr;
    wire [511:0] d_wdata, d_rdata;
    wire [6:0] d_burst;
    wire [63:0] d_mask;
    wire p_read, p_write, p_rdack, p_wrack, p_rdvalid, p_wtake, p_done, p_full;
    wire [25:0] p_rbytes, p_wbytes;
    wire [63:0] p_raddr, p_waddr;
    wire [255:0] p_rdata, p_wdata;

    SoftShell dut (
        .pcie_refclk(pclk), .pcie_pinrst_n(!prst), .nic_refclk(1'b0), .tor_refclk(1'b0),
        .clk_100(clk), .rst_100(reset),
        .role_id_out(role_id), .role_version_out(role_version), .role_status_out(role_status),
        .aslregA_read_in(reg_read), .aslregA_write_in(reg_write), .aslregA_addr_in(reg_addr),
        .aslregA_wrdata_in(reg_wdata), .aslregA_rddata_out(reg_rdata), .aslregA_rdvalid_out(reg_valid),
        .aslregB_read_in(b_read), .aslregB_write_in(1'b0), .aslregB_addr_in('0), .aslregB_wrdata_in('0),
        .aslregB_rddata_out(b_data), .aslregB_rdvalid_out(b_valid),
        .shellreg_rddata_in('0), .shellreg_rdvalid_in(1'b0), .asl_network_active_in(1'b0),
        .nic_clk(clk), .nic_rst(reset), .tor_clk(clk), .tor_rst(reset), .nic_rx_in('0), .tor_rx_in('0),
        .nic_rx_valid_in(1'b0), .nic_rx_error_in(1'b0), .nic_rx_fcs_error_in(1'b0), .nic_rx_fcs_valid_in(1'b0),
        .tor_rx_valid_in(1'b0), .tor_rx_error_in(1'b0), .tor_rx_fcs_error_in(1'b0), .tor_rx_fcs_valid_in(1'b0),
        .nic_tx_ready_in(1'b1), .tor_tx_ready_in(1'b1),
        .ammA_clk(dclk), .ammA_rst(drst), .ammA_ready_in(d_ready),
        .ammA_read_out(d_read), .ammA_write_out(d_write), .ammA_address_out(d_addr),
        .ammA_readdata_in(d_rdata), .ammA_writedata_out(d_wdata), .ammA_burstcount_out(d_burst),
        .ammA_byteenable_out(d_mask), .ammA_readdatavalid_in(d_valid),
        .ammB_clk(dclk), .ammB_rst(drst), .ammB_ready_in(1'b1), .ammB_readdata_in('1), .ammB_readdatavalid_in(1'b1),
        .pcieA_clk(pclk), .pcieA_rst(prst), .pcieB_clk(pclk), .pcieB_rst(prst),
        .pcieA_intack_in(1'b0), .pcieB_intack_in(1'b0), .pcieA_intmax_in('0), .pcieB_intmax_in('0),
        .pcieA_intaux_read_in(1'b0), .pcieB_intaux_read_in(1'b0),
        .pcieA_rdreq_out(p_read), .pcieA_rdack_in(p_rdack), .pcieA_rdaddr_out(p_raddr), .pcieA_rdbytes_out(p_rbytes),
        .pcieA_rddata_in(p_rdata), .pcieA_rddata_wren_in(p_rdvalid), .pcieA_rddata_afull_out(p_full),
        .pcieA_wrreq_out(p_write), .pcieA_wrack_in(p_wrack), .pcieA_wraddr_out(p_waddr), .pcieA_wrbytes_out(p_wbytes),
        .pcieA_wrdata_out(p_wdata), .pcieA_wrdata_rden_in(p_wtake), .pcieA_wrdone_in(p_done),
        .pcieB_rdack_in(1'b0), .pcieB_rddata_in('0), .pcieB_rddata_wren_in(1'b0),
        .pcieB_wrack_in(1'b0), .pcieB_wrdata_rden_in(1'b0), .pcieB_wrdone_in(1'b0)
    );

    localparam int SRC = 'h0fe0, DST = 'h7fe0, SCRATCH = 'h2080;
    localparam logic [63:0] MAGIC = 64'h4655524e41435831;
    byte unsigned memory[0:65535];
    int job_length, job_salt, rbase, wbase, drbase, dwbase, current_case;
    int read_words, write_words, d_reads, d_writes, same_edge, delayed_reads;
    int d_stalls, p_stalls, p_data_stalls, p_done_stalls, cpl_abort, timeline;
    int checked_jobs, checked_bytes, rejected, recovered;
    bit check_traffic, same_response, perturb_readback;
    bit hold_read_ack, hold_read_data, hold_ddr_response, inject_early_data, expect_native_error;

    function automatic byte unsigned data_byte(input int i, salt);
        return 8'((i * 197 + salt * 61) ^ (i >> 2) ^ (i >> 9) ^ (i * salt >> 3));
    endfunction

    task automatic must(input bit test, input string name, input logic [63:0] got = 0,
                        input logic [63:0] expected = 0);
        if (!test) $fatal(1, "FURNACE_SHELL_ASSERT %s case=%0d time=%0t got=%h expected=%h",
                          name, current_case, $time, got, expected);
    endtask

    // The native PCIe owner delays control, payload and write completion separately.
    typedef enum int {P_IDLE, P_READ_DATA, P_WRITE_DATA, P_WRITE_DONE} pstate_t;
    pstate_t pstate;
    int pstep, pdelay;
    logic [63:0] peer_addr, p_stall_addr;
    bit p_stalled, p_stall_write;
    wire peer_reset = prst || reset;
    assign p_rdack = !peer_reset && pstate == P_IDLE && p_read && !hold_read_ack && pstep % 5 == 3;
    assign p_wrack = !peer_reset && pstate == P_IDLE && p_write && pstep % 7 == 4;
    assign p_rdvalid = !peer_reset && (inject_early_data ||
                       (pstate == P_READ_DATA && pdelay == 0 && !hold_read_data && !p_full));
    assign p_wtake = !peer_reset && pstate == P_WRITE_DATA && pdelay == 0;
    assign p_done = !peer_reset && pstate == P_WRITE_DONE && pdelay == 0;
    for (genvar n = 0; n < 32; n++) begin : data_lane
        assign p_rdata[n*8+:8] = inject_early_data ? 8'hdb : memory[16'(peer_addr) + n];
    end
    always @(posedge pclk) begin : pcie_model
        int index;
        byte unsigned expected;
        pstep <= pstep + 1;
        if (peer_reset) begin
            pstate <= P_IDLE;
            p_stalled <= 0;
            pdelay <= 0;
        end else begin
            if (p_stalled && !expect_native_error)
                must((p_stall_write ? p_write && p_waddr == p_stall_addr && p_wbytes == 32 :
                                    p_read && p_raddr == p_stall_addr && p_rbytes == 32),
                     "PCIE_STABLE_WHILE_NO_ACK");
            p_stalled <= (p_read && !p_rdack) || (p_write && !p_wrack);
            p_stall_write <= p_write;
            p_stall_addr <= p_write ? p_waddr : p_raddr;
            if ((p_read && !p_rdack) || (p_write && !p_wrack)) p_stalls <= p_stalls + 1;
            must(!(p_read && p_write), "PCIE_ONE_COMMAND");
            case (pstate)
                P_IDLE: if (p_rdack || p_wrack) begin
                    must(check_traffic, "UNEXPECTED_PCIE_COMMAND");
                    if (p_rdack) begin
                        must(p_rbytes == 32 && p_raddr[4:0] == 0 && p_raddr[11:0] <= 12'hfe0 &&
                             p_raddr == 64'(SRC + 32 * (read_words - rbase)) &&
                             read_words - rbase < (job_length + 31)/32, "PCIE_READ_GEOMETRY", p_raddr, 64'(SRC));
                        read_words <= read_words + 1;
                        peer_addr <= p_raddr;
                        pstate <= P_READ_DATA;
                        pdelay <= 7;
                    end else begin
                        must(p_wbytes == 32 && p_waddr[4:0] == 0 && p_waddr[11:0] <= 12'hfe0 &&
                             p_waddr == 64'(DST + 32 * (write_words - wbase)) &&
                             write_words - wbase < (job_length + 31)/32, "PCIE_WRITE_GEOMETRY", p_waddr, 64'(DST));
                        peer_addr <= p_waddr;
                        pstate <= P_WRITE_DATA;
                        pdelay <= 5;
                    end
                end
                P_READ_DATA: begin
                    if (!p_rdvalid) p_data_stalls <= p_data_stalls + 1;
                    if (pdelay > 0) pdelay <= pdelay - 1;
                    if (p_rdvalid) pstate <= P_IDLE;
                    if (!expect_native_error) must(!(p_read || p_write), "PCIE_NO_NEW_REQ_DURING_READ");
                end
                P_WRITE_DATA: begin
                    if (pdelay > 0) begin
                        p_data_stalls <= p_data_stalls + 1;
                        pdelay <= pdelay - 1;
                    end else begin
                        for (int i = 0; i < 32; i++) begin
                            index = int'(peer_addr) - DST + i;
                            expected = index < job_length ? data_byte(index, job_salt) : 0;
                            if (perturb_readback && index == 0) expected ^= 8'h80;
                            must(p_wdata[i*8+:8] == expected, "PCIE_PAYLOAD_OR_PADDING",
                                 64'(p_wdata[i*8+:8]), 64'(expected));
                            memory[16'(peer_addr) + i] <= p_wdata[i*8+:8];
                        end
                        write_words <= write_words + 1;
                        pstate <= P_WRITE_DONE;
                        pdelay <= 11;
                    end
                    must(!(p_read || p_write), "PCIE_NO_NEW_REQ_DURING_WRITE_DATA");
                end
                P_WRITE_DONE: if (p_done) pstate <= P_IDLE;
                              else begin
                                  p_done_stalls <= p_done_stalls + 1;
                                  pdelay <= pdelay - 1;
                                  must(!(p_read || p_write), "PCIE_NO_NEW_REQ_BEFORE_DONE");
                              end
                default: must(0, "PCIE_PEER_STATE");
            endcase
        end
    end

    logic [511:0] scratch_word = '1;
    bit d_pending, d_stalled;
    logic [610:0] d_hold;
    int dstep, ddelay;
    wire [610:0] d_command = {d_read, d_write, d_addr, d_wdata, d_burst, d_mask};
    wire same_now = same_response && d_read && d_ready;
    wire delayed_now = d_pending && ddelay == 0 && !hold_ddr_response;
    wire flip_now = perturb_readback && d_reads - drbase == int'(delayed_now);
    assign d_ready = !drst && dstep % 11 >= 6;
    assign d_valid = !drst && (same_now || delayed_now);
    assign d_rdata = d_valid ? scratch_word ^ (flip_now ? 512'h80 : 512'b0) : ~scratch_word;
    always @(posedge dclk) begin : ddr_model
        int index, bytes;
        logic [63:0] mask;
        dstep <= dstep + 1;
        if (drst) begin
            d_pending <= 0;
            d_stalled <= 0;
            ddelay <= 0;
        end else begin
            if (d_stalled) must(d_command == d_hold, "DDR_STABLE_WHILE_NOT_READY");
            d_stalled <= (d_read || d_write) && !d_ready;
            d_hold <= d_command;
            if ((d_read || d_write) && !d_ready) d_stalls <= d_stalls + 1;
            must(!(d_read && d_write), "DDR_ONE_COMMAND");
            if (d_pending && ddelay > 0) ddelay <= ddelay - 1;
            if (delayed_now) begin
                delayed_reads <= delayed_reads + 1;
                d_pending <= 0;
            end
            if ((d_read || d_write) && d_ready) begin
                must(check_traffic && d_addr == 26'(SCRATCH / 64) && d_burst == 1 && !d_pending,
                     "DDR_GEOMETRY", 64'(d_addr), 64'(SCRATCH / 64));
                if (d_write) begin
                    index = 64 * (d_writes - dwbase);
                    bytes = job_length - index > 64 ? 64 : job_length - index;
                    must(bytes > 0 && d_writes - dwbase == d_reads - drbase, "DDR_WRITE_ORDER");
                    mask = 64'hffffffffffffffff >> (64 - bytes);
                    must(d_mask == mask, "DDR_TAIL_MASK", d_mask, mask);
                    for (int i = 0; i < 64; i++) if (i < bytes) begin
                        must(d_wdata[i*8+:8] == data_byte(index+i, job_salt), "DDR_WRITE_PAYLOAD",
                             64'(d_wdata[i*8+:8]), 64'(data_byte(index+i, job_salt)));
                        scratch_word[i*8+:8] <= d_wdata[i*8+:8];
                    end
                    d_writes <= d_writes + 1;
                end else begin
                    must(d_writes - dwbase == d_reads - drbase + 1 && d_mask == '1, "DDR_READ_AFTER_WRITE");
                    d_reads <= d_reads + 1;
                    if (same_now) same_edge <= same_edge + 1;
                    else begin
                        d_pending <= 1;
                        ddelay <= 9;
                    end
                end
            end
        end
    end

    always @(posedge clk) begin
        timeline <= timeline + 1;
        if (!reset && dut.role_abort) begin
            must(dut.cpl_ready, "COMPLETION_READY_DURING_ABORT");
            cpl_abort <= cpl_abort + 1;
        end
        must(timeline < 800000, "GLOBAL_TIMEOUT");
    end

    task automatic csr(input bit rd, wr, input int addr, input logic [63:0] value,
                       output logic [63:0] got);
        @(negedge clk);
        reg_read = rd;
        reg_write = wr;
        reg_addr = 18'(addr);
        reg_wdata = value;
        #1;
        must(!reg_valid, "CSR_NOT_COMBINATIONAL");
        @(posedge clk);
        #1;
        must(reg_valid == rd, "CSR_REGISTERED_VALID");
        got = reg_rdata;
        @(negedge clk);
        reg_read = 0;
        reg_write = 0;
        @(posedge clk);
        #1;
        must(!reg_valid, "CSR_VALID_PULSE");
    endtask

    task automatic wr(input int addr, input logic [63:0] data);
        logic [63:0] ignored;
        csr(0, 1, addr, data, ignored);
    endtask
    task automatic rd_eq(input int addr, input logic [63:0] expected, input string tag);
        logic [63:0] actual;
        csr(1, 0, addr, 0, actual);
        must(actual == expected, tag, actual, expected);
    endtask
    task automatic identity;
        rd_eq(0, MAGIC, "MAGIC");
        rd_eq(1, 64'h00020000, "VERSION");
        rd_eq(2, 64'h00024658, "ROLE_ID");
        must(role_version == 32'h00020000 && role_id == 32'h00024658 &&
             dut.asl_id_out == role_id && dut.asl_version_out == role_version &&
             dut.asl_status_out == role_status, "IDENTITY_PINS");
        rd_eq('h2abcd, 0, "UNMAPPED_CSR");
    endtask
    task automatic wait_status(input logic [63:0] mask, expected);
        logic [63:0] actual;
        for (int i = 0; i < 9000; i++) begin
            csr(1, 0, 3, 0, actual);
            if ((actual & mask) == expected) return;
            repeat (17) @(posedge clk);
        end
        must(0, "ROLE_STATUS_TIMEOUT", actual, expected);
    endtask

    task automatic configure(input int length, input logic [63:0] source, destination, scratch,
                             input int enable, input logic [31:0] e32, input logic [63:0] e64);
        wr(5, 64'(length));
        wr(6, source);
        wr(7, destination);
        wr(8, scratch);
        wr(9, 64'(enable));
        wr(10, 64'(e32));
        wr(11, e64);
    endtask
    task automatic reject_job(input int length, input logic [63:0] src, dst, scratch, input int code);
        int r, w, dr, dw;
        r = read_words; w = write_words; dr = d_reads; dw = d_writes;
        configure(length, src, dst, scratch, 0, 0, 0);
        wr(4, 1);
        rd_eq(3, 4, "REJECTED_JOB_STATUS");
        rd_eq(21, 64'(code), "REJECTED_JOB_CODE");
        repeat (40) @(posedge clk);
        must(read_words == r && write_words == w && d_reads == dr && d_writes == dw, "REJECTED_JOB_TRAFFIC");
        wr(4, 2);
        rd_eq(21, 0, "CLEAR_REJECTED_JOB");
        rejected++;
    endtask

    task automatic seed_job(input int length, salt, input bit same, perturb);
        job_length = length;
        job_salt = salt;
        same_response = same;
        perturb_readback = perturb;
        rbase = read_words; wbase = write_words; drbase = d_reads; dwbase = d_writes;
        for (int i = 0; i < ((length + 31) / 32) * 32; i++) begin
            memory[SRC+i] = data_byte(i, salt);
            memory[DST+i] = 8'ha5;
        end
        check_traffic = 1;
    endtask

    task automatic diagnostic_known_answer;
        logic [63:0] words[8], status, first_in, last_crc;
        int r, w, dr, dw;
        current_case++;
        r = read_words; w = write_words; dr = d_reads; dw = d_writes;
        rd_eq('h13d, 512, "DIAGNOSTIC_WIDTH");
        rd_eq('h11d, 0, "DIAGNOSTIC_RESET_STATUS");
        wr('h101, 3);
        wr('h100, 1);
        for (int i = 0; i < 8; i++) begin
            words[i] = 64'ha1b2c3d4e5f6e7d8 ^ 64'(i);
        end
        words[0] = 64'h3837363534333231;
        words[1] = 64'h0123456789abcd39;
        for (int i = 0; i < 8; i++) wr('h102+i, words[i]);
        wr('h10a, 'h1ff);
        wr('h10b, 7);
        wr('h10c, 'he3069283);
        wr('h10d, 64'hae8b14860a799888);
        wr('h100, 4);
        repeat (24) @(posedge clk);
        csr(1, 0, 'h11d, 0, status);
        must((status & 31) == 13, "DIAGNOSTIC_CAPTURE_STATUS", status & 31, 13);
        for (int i = 0; i < 8; i++) rd_eq('h110+i, words[i], "DIAGNOSTIC_BYTE_EXACT_PAYLOAD");
        rd_eq('h118, 'h1ff, "DIAGNOSTIC_KEEP");
        rd_eq('h119, 1, "DIAGNOSTIC_LAST");
        rd_eq('h11a, 'he3069283, "DIAGNOSTIC_CRC32C");
        rd_eq('h11b, 64'hae8b14860a799888, "DIAGNOSTIC_CRC64_NVME");
        rd_eq('h11c, 0, "DIAGNOSTIC_FLAGS");
        rd_eq('h11f, 1, "DIAGNOSTIC_INPUT_COUNT");
        rd_eq('h120, 1, "DIAGNOSTIC_PAYLOAD_COUNT");
        rd_eq('h121, 1, "DIAGNOSTIC_RESULT_COUNT");
        csr(1, 0, 'h122, 0, first_in);
        csr(1, 0, 'h127, 0, last_crc);
        must(last_crc == first_in + 16, "DIAGNOSTIC_CYCLES", last_crc-first_in, 16);
        wr('h100, 24);
        wr('h100, 2);
        wait_status(1, 0);
        must(read_words == r && write_words == w && d_reads == dr && d_writes == dw,
             "DIAGNOSTIC_MUST_NOT_USE_TRANSPORT");
        $display("DIAGNOSTIC checked=ascii9 payload_beats=1 results=1 cycles=%0d", last_crc-first_in);
    endtask

    @TRACE@

    task automatic normal_job(input int length, salt, enable, input logic [31:0] e32, c32,
                              input logic [63:0] e64, c64, input int flags,
                              input bit snapshot, same, perturb, trace);
        logic [63:0] seq_before, cycles;
        byte unsigned exp_byte;
        int words, chunks;
        current_case++;
        if (trace) begin_trace();
        csr(1, 0, 22, 0, seq_before);
        seed_job(length, salt, same, perturb);
        hold_read_ack = snapshot;
        configure(length, 64'(SRC), 64'(DST), 64'(SCRATCH), enable, e32, e64);
        wr(4, 1);
        if (snapshot) begin
            wait_status(1, 1);
            configure(65, 'h2000, 'h3800, 'h10c0, 0, 0, 0);
            wr(4, 1);
            rd_eq(21, 1, "BUSY_REJECT_CODE");
            rejected++;
            hold_read_ack = 0;
        end
        wait_status(15, (snapshot || flags != 0) ? 14 : 10);
        rd_eq(12, 64'(c32), "ROLE_CRC32C");
        rd_eq(13, c64, "ROLE_CRC64_NVME");
        rd_eq(14, 64'(flags), "ROLE_FLAGS");
        csr(1, 0, 15, 0, cycles);
        must(cycles > 0, "ROLE_ACTIVE_CYCLES");
        rd_eq(16, 64'(length), "ROLE_LOGICAL_BYTES");
        chunks = (length+63)/64;
        words = (length+31)/32;
        rd_eq(17, 64'(chunks), "ROLE_DDR_READ_COUNT");
        rd_eq(18, 64'(chunks), "ROLE_DDR_WRITE_COUNT");
        rd_eq(19, 64'(words), "ROLE_DMA_READ_COUNT");
        rd_eq(20, 64'(words), "ROLE_DMA_WRITE_COUNT");
        rd_eq(21, flags != 0 ? 8 : snapshot ? 1 : 0, "ROLE_ERROR_CODE");
        rd_eq(22, seq_before + 1, "ROLE_SEQUENCE");
        must(d_reads-drbase == chunks && d_writes-dwbase == chunks &&
             read_words-rbase == words && write_words-wbase == words, "NATIVE_TRANSACTION_COUNTS");
        for (int i = 0; i < words*32; i++) begin
            exp_byte = i < length ? data_byte(i, salt) : 0;
            if (perturb && i == 0) exp_byte ^= 8'h80;
            must(memory[DST+i] == exp_byte, "HOST_MEMORY_READBACK", 64'(memory[DST+i]), 64'(exp_byte));
        end
        check_traffic = 0;
        checked_jobs++;
        checked_bytes += length;
        $display("JOB len=%0d salt=%0d cycles=%0d ddr_chunks=%0d pcie_words=%0d crc32=%08h crc64=%016h flags=%0d",
                 length, salt, cycles, chunks, words, c32, c64, flags);
        if (trace) end_trace(perturb);
    endtask

    task automatic fault_job(input int fault);
        current_case++;
        seed_job(129, 151+fault, 0, 0);
        hold_read_ack = fault == 0;
        hold_read_data = fault == 1;
        hold_ddr_response = fault >= 2;
        configure(129, 64'(SRC), 64'(DST), 64'(SCRATCH), 0, 0, 0);
        wr(4, 1);
        case (fault)
            0: begin
                wait (p_read);
                @(negedge pclk);
                expect_native_error = 1;
                inject_early_data = 1;
                @(negedge pclk);
                inject_early_data = 0;
                wait_status(14, 6);
                rd_eq(21, 6, "NATIVE_TRANSPORT_ERROR");
                identity();
                @(negedge pclk); prst = 1;
            end
            1: begin
                wait (pstate == P_READ_DATA);
                @(negedge pclk); prst = 1;
                wait_status(14, 6);
                rd_eq(21, 6, "REMOTE_PCIE_RESET_ERROR");
                identity();
            end
            2: begin
                wait (d_pending);
                @(negedge dclk); drst = 1;
                wait_status(14, 6);
                rd_eq(21, 7, "REMOTE_DDR_RESET_ERROR");
                identity();
            end
            3: begin
                wait (d_pending);
                @(negedge clk); reset = 1;
                repeat (15) @(negedge clk);
                reset = 0;
                repeat (12) @(negedge clk);
                must(d_pending && role_status[0], "ROLE_RESET_MUST_AWAIT_DDR_DRAIN");
                @(negedge dclk); hold_ddr_response = 0;
                wait_status(15, 0);
                rd_eq(22, 0, "ROLE_RESET_CLEARED_SEQUENCE");
                identity();
            end
            default: must(0, "UNKNOWN_FAULT");
        endcase
        must(write_words == wbase, "CANCELLED_JOB_LEAKED_OUTPUT");
        if (fault < 2) begin
            repeat (10) @(negedge pclk);
            prst = 0;
        end else if (fault == 2) begin
            repeat (10) @(negedge dclk);
            drst = 0;
        end
        hold_read_ack = 0; hold_read_data = 0; hold_ddr_response = 0; expect_native_error = 0;
        check_traffic = 0;
        wait_status(1, 0);
        rd_eq(12, 0, "NO_CANCELLED_CRC32C");
        rd_eq(13, 0, "NO_CANCELLED_CRC64");
        recovered++;
        $display("FAULT settled=%0d role_identity_observed=1", fault);
    endtask

    typedef struct packed {
        int fault, length, salt, enable;
        logic [31:0] e32, c32;
        logic [63:0] e64, c64;
        int flags;
        bit snapshot, same, perturb, trace;
    } job_t;
    @JOB_PLAN@

    initial begin : scenario
        logic [63:0] got;
        job_t job;
        repeat (12) @(negedge pclk); prst = 0;
        repeat (8) @(negedge dclk); drst = 0;
        repeat (8) @(negedge clk); reset = 0;
        wait_status(1, 0);
        identity();
        @(negedge clk); b_read = 1;
        @(posedge clk); #1;
        must(b_valid && b_data == 0 && {dut.shellreg_read_out, dut.shellreg_write_out,
             dut.use_asl_network_out, dut.nic_tx_valid_out, dut.tor_tx_valid_out,
             dut.ammB_write_out, dut.ammB_read_out, dut.pcieB_rdreq_out, dut.pcieB_wrreq_out,
             dut.pcieA_intreq_out, dut.pcieB_intreq_out} == 0 && dut.pcieB_rddata_afull_out,
             "UNUSED_PORTS");
        @(negedge clk); b_read = 0;
        wr(5, 17);
        csr(1, 1, 5, 19, got);
        must(got == 17, "CSR_SIMULTANEOUS_READ_OLD_VALUE", got, 17);
        rd_eq(5, 19, "CSR_WRITE_COMMITS");

        reject_job(64, 64'(SRC+1), 64'(DST), 64'(SCRATCH), 2);
        reject_job(64, 64'hffffffffffffffe0, 64'(DST), 64'(SCRATCH), 3);
        reject_job(64, 64'(SRC), 64'(DST), 64'h80000000, 4);
        reject_job(65, 64'(SRC), 64'(SRC+32), 64'(SCRATCH), 5);
        diagnostic_known_answer();
        foreach (PLAN[i]) begin
            job = PLAN[i];
            if (job.fault >= 0) fault_job(job.fault);
            normal_job(job.length, job.salt, job.enable, job.e32, job.c32, job.e64, job.c64,
                       job.flags, job.snapshot, job.same, job.perturb, job.trace);
        end
        must(d_stalls > 0 && same_edge > 0 && delayed_reads > 0 && p_stalls > 0 &&
             p_data_stalls > 0 && p_done_stalls > 0 && cpl_abort > 0 && recovered == 4 && rejected == 5,
             "TRANSPORT_COVERAGE");
        $display("COVER jobs=%0d bytes=%0d same_edge=%0d delayed=%0d ddr_stall=%0d pcie_stall=%0d data_stall=%0d completion_stall=%0d abort_ready=%0d rejected=%0d recovered=%0d",
                 checked_jobs, checked_bytes, same_edge, delayed_reads, d_stalls, p_stalls, p_data_stalls,
                 p_done_stalls, cpl_abort, rejected, recovered);
        $display("FURNACE_SOFTSHELL_PASS");
        $finish;
    end
endmodule
"""


TRACE_SCOPES = (
    ("SoftShell", "dut", (
        ("clk_100", 1), ("rst_100", 1), ("ammA_clk", 1), ("ammA_rst", 1), ("pcieA_clk", 1),
        ("pcieA_rst", 1), ("ammA_ready_in", 1), ("ammA_read_out", 1), ("ammA_write_out", 1),
        ("ammA_address_out", 26), ("ammA_writedata_out", 512), ("ammA_byteenable_out", 64),
        ("ammA_readdata_in", 512), ("ammA_readdatavalid_in", 1), ("pcieA_rdreq_out", 1),
        ("pcieA_rdack_in", 1), ("pcieA_rddata_wren_in", 1), ("pcieA_rdaddr_out", 64),
        ("pcieA_rddata_in", 256), ("pcieA_wrreq_out", 1), ("pcieA_wrack_in", 1),
        ("pcieA_wrdata_rden_in", 1), ("pcieA_wrdone_in", 1), ("pcieA_wraddr_out", 64),
        ("pcieA_wrdata_out", 256),
    )),
    ("SoftShell/pcie_a_dma", "dut.pcie_a_dma", (
        ("state", 3), ("cmd_push", 1), ("cmd_take", 1), ("rx_push", 1), ("rx_release", 1),
        ("tx_take", 1), ("cpl_push", 1), ("cpl_take", 1),
    )),
    ("SoftShell/role", "dut.role", (
        ("state", 4), ("remaining", 32), ("incoming_q", 512), ("readback_q", 512),
        ("payload_q", 512), ("packet_active", 1),
    )),
    ("SoftShell/role/ddr_mailbox", "dut.role.ddr_mailbox", (
        ("source_state", 2), ("ddr_state", 3), ("request_q", 1), ("acknowledge_q", 1),
    )),
    ("SoftShell/role/u_furnace_x1_top", "dut.role.u_furnace_x1_top", (
        ("rst_n", 1), ("s_axis_tvalid", 1), ("s_axis_tready", 1), ("s_axis_tlast", 1),
        ("s_axis_tdata", 512), ("s_axis_tkeep", 64), ("m_axis_tvalid", 1),
        ("m_axis_tready", 1), ("m_axis_tlast", 1), ("m_axis_tdata", 512), ("m_axis_tkeep", 64),
        ("m_crc_valid", 1), ("m_crc_ready", 1), ("m_crc32c", 32), ("m_crc64_nvme", 64),
    )),
)


def trace_sv():
    # The registered runner has no --trace flag. Dump only real sampled nets,
    # naming the full fitted Shell instance path instead of the testbench path.
    scopes = []
    declarations = ["$version Furnace projected Verilator port and state activity $end",
                    "$timescale 1ps $end", "$scope module Shell $end"]
    samples = []
    paths = {}
    for path, obj, signals in TRACE_SCOPES:
        wanted = path.split("/")
        common = next((i for i, (a, b) in enumerate(zip(scopes, wanted)) if a != b),
                      min(len(scopes), len(wanted)))
        declarations.extend(["$upscope $end"] * (len(scopes) - common))
        declarations.extend(f"$scope module {name} $end" for name in wanted[common:])
        scopes = wanted
        for signal, width in signals:
            i = len(samples)
            code = f"v{i}"
            declarations.append(f"$var wire {width} {code} {signal}" +
                                (f" [{width - 1}:0]" if width > 1 else "") + " $end")
            samples.append(f"""        trace_net(init, {i}, {width}, "{code}", 512'({obj}.{signal}));""")
            paths[f"Shell/{path}/{signal}"] = {"width": width, "code": code}
    declarations.extend(["$upscope $end"] * (1 + len(scopes)) + ["$enddefinitions $end"])
    header = r"\n".join(declarations)
    setup = f'        $fwrite(trace_fd, "{header}\\n");'
    dump = r"""
    int trace_fd, trace_samples;
    realtime trace_origin;
    logic [511:0] previous[0:@MAX@];
    task automatic trace_net(input bit init, input int slot, width, input string code, input logic [511:0] value);
        if (init || value != previous[slot]) begin
            if (width == 1) $fwrite(trace_fd, "%b%s\n", value[0], code);
            else $fwrite(trace_fd, "b%0b %s\n", value, code);
            previous[slot] = value;
        end
    endtask
    task automatic trace_sample(input bit init);
        if (!init) begin
            trace_samples++;
            must(trace_samples < 30000, "TRACE_SAMPLE_BOUND");
            $fwrite(trace_fd, "#%0d\n", longint'(($realtime - trace_origin) * 1000.0));
        end
@SIGNALS@
    endtask
    task automatic begin_trace;
        if (trace_fd == 0) begin
            trace_fd = $fopen("workload.vcd", "w");
            must(trace_fd != 0, "TRACE_OPEN");
            trace_origin = $realtime;
@HEADER@
            $fwrite(trace_fd, "#0\n$dumpvars\n");
            trace_sample(1);
            $fwrite(trace_fd, "$end\n");
        end
    endtask
    task automatic end_trace(input bit more);
        if (!more) begin
            $fclose(trace_fd);
            trace_fd = 0;
        end
    endtask
    always @(clk or dclk or pclk) begin
        #1ps;
        if (trace_fd != 0) trace_sample(0);
    end
"""
    return dump.replace("@MAX@", str(len(samples)-1)).replace("@HEADER@", setup).replace(
        "@SIGNALS@", "\n".join(samples)), paths


def scenario(jobs):
    plan = []
    expected = []

    def job(length, salt, snapshot, same, perturb, trace, fault=-1):
        data = bytearray(generated(length, salt))
        if perturb:
            data[0] ^= 0x80
        c32, c64, _, _ = result(data, 0, 0, 0)
        enable = 3 if length != 257 else 2
        e32 = c32 ^ int(length == 65 or snapshot)
        e64 = c64 ^ int(length == 257)
        flags = enable & (int(c32 != e32) | (int(c64 != e64) << 1))
        plan.append(f"'{{{fault}, {length}, {salt}, {enable}, 32'h{e32:08x}, 32'h{c32:08x}, "
                    f"64'h{e64:016x}, 64'h{c64:016x}, {flags}, {snapshot}, {same}, {perturb}, {trace}}}")
        expected.append({"length": length, "salt": salt, "crc32c": c32, "crc64_nvme": c64, "flags": flags,
                         "expected_crc32c": e32, "expected_crc64_nvme": e64, "check_enable": enable,
                         "ddr_readback_perturbed": bool(perturb), "activity_trace": bool(trace)})

    for params in jobs:
        job(*params)
    for fault, (length, salt) in enumerate(RECOVERY):
        job(length, salt, 0, fault % 2, 0, 0, fault)
    declarations = f"localparam job_t PLAN[0:{len(plan)-1}] = '{{\n        " + ",\n        ".join(plan) + "\n    };"
    trace, paths = trace_sv()
    return INTEGRATION_TB.replace("@TRACE@", trace).replace("@JOB_PLAN@", declarations), expected, paths


def run_integration(logdir, activity, *, jobs=JOBS):
    tb, expected, paths = scenario(jobs)
    sim = simulate("furnace_softshell_test", [*PLATFORM, SOURCES, *rtl_sources(constraints=True)],
                   {"softshell_tb.sv": tb},
                   logdir, defines=["USE_ECC_DDR"], libs=VENDOR, timeout=3600, activity_destination=activity)
    output = phase_text(sim, "run")
    require(sim["runner_exit"] == 0 and "FURNACE_SOFTSHELL_PASS" in output,
            f"SoftShell integration failed: {logdir}")
    rows = re.findall(r"^JOB len=(\d+) salt=(\d+) cycles=(\d+) ddr_chunks=(\d+) pcie_words=(\d+) "
                      r"crc32=([0-9a-f]{8}) crc64=([0-9a-f]{16}) flags=(\d+)$", output, re.MULTILINE)
    require(len(rows) == len(expected), "Missing independently checked SoftShell jobs")
    for row, item in zip(rows, expected, strict=True):
        length, salt, cycles, chunks, words = map(int, row[:5])
        require((length, salt, int(row[5], 16), int(row[6], 16), int(row[7])) ==
                tuple(item[k] for k in ("length", "salt", "crc32c", "crc64_nvme", "flags"))
                and cycles > 0 and chunks == (length + 63) // 64 and words == (length + 31) // 32,
                "Observed job evidence differs")
        item.update(cycles=cycles, ddr_chunks=chunks, pcie_words_per_direction=words)
    cover = re.search(r"^COVER (.+)$", output, re.MULTILINE)
    require(cover is not None, "Missing measured transport coverage")
    coverage = {k: int(v) for k, v in (part.split("=") for part in cover[1].split())}
    require(coverage["jobs"] == len(rows) and coverage["bytes"] == sum(x["length"] for x in expected)
            and all(coverage[k] > 0 for k in ("same_edge", "delayed", "ddr_stall", "pcie_stall", "data_stall",
                                            "completion_stall", "abort_ready"))
            and coverage["rejected"] == 5 and coverage["recovered"] == 4,
            "Incomplete observed SoftShell coverage")
    for fault in range(4):
        require(f"FAULT settled={fault} role_identity_observed=1" in output, f"Missing fault witness {fault}")
    require("DIAGNOSTIC checked=ascii9 payload_beats=1 results=1 cycles=16" in output,
            "Missing diagnostic CSR readback witness")
    raw = Path(activity).read_text(encoding="ascii")
    changes = {}
    for suffix in ("SoftShell/clk_100", "SoftShell/ammA_clk", "SoftShell/pcieA_clk",
                   "SoftShell/pcieA_rdreq_out", "SoftShell/pcieA_wrreq_out",
                   "SoftShell/ammA_read_out", "SoftShell/ammA_write_out",
                   "SoftShell/role/u_furnace_x1_top/m_crc_valid"):
        signal = paths["Shell/" + suffix]
        changes[suffix] = len(re.findall(rf"^[01]{signal['code']}$", raw, re.MULTILINE)) - 1
    ticks = [int(value) for value in re.findall(r"^#(\d+)$", raw, re.MULTILINE)]
    require(ticks and ticks[0] == 0 and all(a < b for a, b in zip(ticks, ticks[1:]))
            and all(count > 0 for count in changes.values()), "VCD is not ordered, active and port-mapped")
    return {"schema": "furnace-softshell-verification/v1", "status": "passed", "physical_execution": False,
            "simulation": sim, "mismatch_count": 0, "transport_coverage": coverage, "jobs": expected,
            "source_sha256": hashes(["tests/bedrock_integration.py", "tests/reference.py"]),
            "core_clock_hz": 100000000, "diagnostic_csr": {"checked": "ascii9", "cycles": 16},
            "activity": {"path": str(activity), "sha256": sha(activity), "bytes": Path(activity).stat().st_size,
                         "end_ps": ticks[-1], "instances": paths, "observed_transitions": changes,
                         "simulation_clock_period_ps": {"clk_100": 10000, "ammA_clk": 14000, "pcieA_clk": 18000},
                         "jobs": [x["length"] for x in expected if x["activity_trace"]],
                         "scope": "simulated DUT nets; fitted mapping and clock interpretation require review"}}


def main():
    argparse.ArgumentParser(description=__doc__, allow_abbrev=False).parse_args()
    out = ROOT / "evidence/furnace-softshell.json"
    vcd = ROOT / "evidence/furnace-owned-workload.vcd"
    require(not out.exists() and not vcd.exists(), "SoftShell report and activity capture must be fresh")
    logs = attempt_logs(out)
    staged_vcd = logs / "workload.vcd"
    report = run_integration(logs / "simulation", staged_vcd)
    with vcd.open("xb") as target, staged_vcd.open("rb") as source:
        shutil.copyfileobj(source, target)
    report["activity"]["path"] = str(vcd)
    write_report(out, report)
    print(f"SoftShell: {len(report['jobs'])} DMA/DDR jobs verified; {out}")


if __name__ == "__main__":
    main()
