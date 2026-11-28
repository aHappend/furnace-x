`timescale 1ns/1ps
`ifndef TB_WIDTH
`define TB_WIDTH 512
`endif
`ifndef TB_MAX_BYTES
`define TB_MAX_BYTES 9216
`endif
`ifndef TB_MAX_SG
`define TB_MAX_SG 16
`endif

module tb_furnace_x3;
    localparam int WIDTH = `TB_WIDTH, LANES = WIDTH / 8;
    logic clk = 0;
    always #5 clk = !clk;
    logic rst_n = 0, dma_enable = 0;
    logic [WIDTH-1:0] s_axis_tdata = 0, dma_rsp_data = 0;
    logic [LANES-1:0] s_axis_tkeep = 0, dma_rsp_keep = 0;
    logic s_axis_tvalid = 0, s_axis_tlast = 0;
    wire s_axis_tready;
    logic [1:0] s_check_enable = 0;
    logic [31:0] s_expected_crc32c = 0;
    logic [63:0] s_expected_crc64_nvme = 0;
    wire [WIDTH-1:0] m_axis_tdata;
    wire [LANES-1:0] m_axis_tkeep;
    wire m_axis_tvalid, m_axis_tlast;
    logic m_axis_tready = 0, m_crc_ready = 0, m_meta_ready = 0;
    wire m_crc_valid, m_crc_protocol_error, m_meta_valid;
    wire [31:0] m_crc32c, m_packet_bytes, m_rss_hash, m_action;
    wire [63:0] m_crc64_nvme;
    wire [1:0] m_crc_mismatch;
    wire [511:0] m_header;
    wire m_rss_valid, m_rule_hit;
    wire [5:0] m_rule_index;
    logic cfg_valid = 0, cfg_enable = 0;
    logic [1:0] cfg_op = 0;
    logic [5:0] cfg_index = 0;
    logic [511:0] cfg_value = 0, cfg_mask = 0;
    logic [31:0] cfg_action = 0;
    logic [327:0] cfg_rss_key = 0;
    wire cfg_ready;
    logic q_cfg_valid = 0, q_cfg_enable = 0, db_valid = 0, ctl_ready = 0;
    logic [2:0] q_cfg_id = 0, db_queue = 0;
    logic [63:0] q_cfg_ring_base = 0;
    logic [8:0] q_cfg_ring_entries = 0;
    logic [15:0] q_cfg_quantum = 0, q_cfg_burst = 0;
    logic [31:0] q_cfg_rate = 0, db_producer = 0;
    wire q_cfg_ready, db_ready, ctl_valid;
    wire [2:0] ctl_queue, ctl_code;
    wire dma_rd_valid, dma_rsp_ready, dma_cpl_valid, dma_idle;
    wire [63:0] dma_rd_addr;
    wire [15:0] dma_rd_len;
    logic dma_rd_ready = 0, dma_rsp_valid = 0, dma_rsp_last = 0, dma_rsp_error = 0;
    logic dma_cpl_ready = 0;
    wire [2:0] dma_cpl_queue, dma_cpl_status;
    wire [31:0] dma_cpl_cookie, dma_cpl_bytes;

    furnace_x3_top #(.DATA_WIDTH(WIDTH), .MAX_PACKET_BYTES(`TB_MAX_BYTES), .MAX_SG(`TB_MAX_SG)) dut (.*);

    task automatic require(input bit ok, input string what);
        if (!ok) $fatal(1, "CHECK:%s cycle=%0d", what, cycle);
    endtask

    int cycle = 0, first_in, last_in, first_out, meta_edge;
    int oracle_fd, op, seed, row_index = 0, scenario_start;
    int done_dma = 0, done_legacy = 0, done_errors = 0, done_resets = 0;
    int depth[8], wraps[8], seen[8];
    int q, slot, produced, declared, count, nseg, status, fault, cancel_phase;
    int rule, mismatch, malformed_keep, strict_timing, have_row = 0;
    logic [31:0] input_cookie, exp_cookie, crc32, rss, action;
    logic [63:0] crc64;
    logic [511:0] header;
    logic [7:0] flags;
    int packet_pos, crc_count, meta_count, completions, requests, out_bytes;
    int reads_total, read_offset, read_pending, response_delay, response_beat, last_response, unpack_through;
    int final_byte_edge, assembly_terminal_edge;
    int request_addr[33], request_len[33];
    bit score = 0, random_stalls = 0;
    bit emit_oracle = 0;
    bit rsp_fire = 0, suppress_ctl = 0;
    logic [31:0] rng = 1;
    byte unsigned data[9216], mem[1<<19];
    byte unsigned observed_data[9216];
    logic [247:0] observed_row;

    function automatic int ring_base(input int queue_id);
        return 'h1000 + queue_id * 'h2000;
    endfunction

    bit hold_payload, hold_crc, hold_meta, hold_req, hold_cpl, hold_ctl;
    logic [WIDTH+LANES:0] old_payload;
    logic [98:0] old_crc;
    logic [615:0] old_meta;
    logic [79:0] old_req;
    logic [69:0] old_cpl;
    logic [5:0] old_ctl;
    always @(posedge clk) begin
        cycle++;
        if (!rst_n) begin
            hold_payload = 0;
            hold_crc = 0;
            hold_meta = 0;
            hold_req = 0;
            hold_cpl = 0;
            hold_ctl = 0;
            rsp_fire = 0;
            unpack_through = 0;
            require(!({m_axis_tvalid, m_crc_valid, m_meta_valid, cfg_ready, s_axis_tready,
                       q_cfg_ready, db_ready, ctl_valid, dma_rd_valid, dma_rsp_ready,
                       dma_cpl_valid, dma_idle}), "RESET_OUTPUT_ZERO");
        end else begin
            require(!hold_payload || (m_axis_tvalid && old_payload == {m_axis_tdata, m_axis_tkeep, m_axis_tlast}),
                    "PAYLOAD_STALL");
            require(!hold_crc || (m_crc_valid && old_crc == {m_crc32c, m_crc64_nvme, m_crc_mismatch, m_crc_protocol_error}),
                    "CRC_STALL");
            require(!hold_meta || (m_meta_valid && old_meta == {m_header, m_packet_bytes, m_rss_hash,
                    m_rss_valid, m_rule_hit, m_rule_index, m_action}), "META_STALL");
            require(!hold_req || (dma_rd_valid && old_req == {dma_rd_addr, dma_rd_len}), "REQUEST_STALL");
            require(!hold_cpl || (dma_cpl_valid && old_cpl == {dma_cpl_queue, dma_cpl_cookie, dma_cpl_status, dma_cpl_bytes}),
                    "COMPLETION_STALL");
            require(!hold_ctl || (ctl_valid && old_ctl == {ctl_queue, ctl_code}), "CONTROL_STALL");
            hold_payload = m_axis_tvalid && !m_axis_tready;
            old_payload = {m_axis_tdata, m_axis_tkeep, m_axis_tlast};
            hold_crc = m_crc_valid && !m_crc_ready;
            old_crc = {m_crc32c, m_crc64_nvme, m_crc_mismatch, m_crc_protocol_error};
            hold_meta = m_meta_valid && !m_meta_ready;
            old_meta = {m_header, m_packet_bytes, m_rss_hash, m_rss_valid, m_rule_hit, m_rule_index, m_action};
            hold_req = dma_rd_valid && !dma_rd_ready;
            old_req = {dma_rd_addr, dma_rd_len};
            hold_cpl = dma_cpl_valid && !dma_cpl_ready;
            old_cpl = {dma_cpl_queue, dma_cpl_cookie, dma_cpl_status, dma_cpl_bytes};
            hold_ctl = ctl_valid && !ctl_ready;
            old_ctl = {ctl_queue, ctl_code};
            if (cycle <= unpack_through)
                require(!dma_rsp_ready, "REGISTERED_RESPONSE_UNPACK");
            rsp_fire = dma_rsp_valid && dma_rsp_ready;
            if (rsp_fire) begin
                unpack_through = cycle + $countones(dma_rsp_keep);
                if (dma_rsp_last) last_response = cycle;
            end
            if (!score) begin
                require(!m_axis_tvalid && !m_crc_valid && !m_meta_valid && !dma_cpl_valid && !dma_rd_valid,
                        "STALE_OR_UNOWNED_TRAFFIC");
            end else begin
                require(cycle - scenario_start < 200_000, "BOUNDED_TRANSACTION_PROGRESS");
                if (s_axis_tvalid && s_axis_tready) begin
                    if (first_in == 0) first_in = cycle;
                    if (s_axis_tlast) last_in = cycle;
                end

                // Observe internal staging only for the admitted edge contract.
                if (dma_enable) begin
                    if (rsp_fire)
                        require(!dut.g_legal.dma_engine.payload_write, "PAYLOAD_RAM_WRITE_ON_RESPONSE_EDGE");
                    if (dut.g_legal.dma_engine.payload_write &&
                        dut.g_legal.dma_engine.packet_written == count-1)
                        final_byte_edge = cycle;
                    if (dut.g_legal.dma_engine.state == dut.g_legal.dma_engine.RAM_READ)
                        require(final_byte_edge != 0 && cycle >= final_byte_edge+2, "SYNCHRONOUS_PAYLOAD_RAM_READ");
                    if (dut.g_legal.dma_engine.state == dut.g_legal.dma_engine.RAM_APPEND &&
                        dut.g_legal.dma_engine.beat_assembled)
                        assembly_terminal_edge = cycle;
                    if (dut.g_legal.pkt_valid)
                        require(assembly_terminal_edge != 0 && cycle >= assembly_terminal_edge+2, "SG_REGISTERED_ASSEMBLY");
                end
                if (dma_rd_valid && dma_rd_ready) begin
                    require(dma_enable && read_pending == 0 && requests < reads_total, "UNEXPECTED_DMA_READ");
                    if (requests == 0)
                        require(dma_rd_addr == 64'(request_addr[0]) && dma_rd_len == 32, "RING_ADDRESS");
                    else
                        require(dma_rd_addr == 64'(request_addr[requests]) &&
                                dma_rd_len == 16'(request_len[requests]), "SG_READ_RANGE_ORDER");
                    read_pending = request_len[requests];
                    read_offset = 0;
                    response_beat = 0;
                    response_delay = 1 + (random_stalls ? int'(rng[4:3]) : 0);
                    requests++;
                end
                if (status != 0)
                    require(!m_axis_tvalid && !m_crc_valid && !m_meta_valid, "ERROR_EMITTED_PACKET");
                if (m_axis_tvalid) begin
                    if (first_out == 0) first_out = cycle;
                    if (dma_enable) require(requests == reads_total && read_pending == 0 &&
                                            cycle > last_response + 2, "REGISTERED_PAYLOAD_BOUNDARY");
                end
                if (m_axis_tvalid && m_axis_tready) begin
                    for (int lane = 0; lane < LANES; lane++) begin
                        bit keep;
                        if (malformed_keep != 0)
                            keep = (lane == 0 || lane == 2);
                        else
                            keep = packet_pos < out_bytes;
                        require(m_axis_tkeep[lane] == keep, "SG_ASSEMBLY_KEEP");
                        if (keep) begin
                            if (emit_oracle) observed_data[packet_pos] = m_axis_tdata[8*lane+:8];
                            if (m_axis_tdata[8*lane+:8] != data[packet_pos])
                                $fatal(1, "CHECK:SG_ASSEMBLY_BYTE row=%0d offset=%0d got=%02h expected=%02h",
                                       row_index, packet_pos, m_axis_tdata[8*lane+:8], data[packet_pos]);
                            packet_pos++;
                        end
                    end
                    require(m_axis_tlast == (packet_pos == out_bytes), "PAYLOAD_TERMINAL");
                end
                if (m_crc_valid && m_crc_ready) begin
                    require(crc_count == 0 && (malformed_keep != 0 ||
                            (m_crc32c == crc32 && m_crc64_nvme == crc64)), "CRC_VALUE");
                    require(m_crc_mismatch == 2'(mismatch) && m_crc_protocol_error == (malformed_keep != 0),
                            "CRC_CHECK_OR_PROTOCOL");
                    if (emit_oracle) observed_row[95:0] = {m_crc64_nvme,m_crc32c};
                    crc_count++;
                end
                if (m_meta_valid) begin
                    if (meta_edge == 0) meta_edge = cycle;
                    require(m_rss_hash == rss && m_rss_valid == flags[2], "RSS_VALUE");
                    require(m_rule_hit == flags[3] && m_rule_index == 6'(rule) && m_action == action,
                            "CLASSIFIER_PRIORITY");
                    if (m_header != header)
                        $fatal(1, "CHECK:HEADER_VALUE row=%0d got=%0128h expected=%0128h", row_index, m_header, header);
                    require(m_packet_bytes == 32'(out_bytes) && m_header[442:441] == flags[1:0], "META_LENGTH_FLAGS");
                    if (m_meta_ready) begin
                        require(meta_count == 0, "DUPLICATE_METADATA");
                        if (emit_oracle)
                            observed_row[167:96] = {4'b0,m_rule_hit,m_rss_valid,m_header[442:441],
                                                     m_rss_hash,m_packet_bytes};
                        meta_count++;
                    end
                end
                if (dma_cpl_valid) begin
                    require(dma_enable && completions == 0 && dma_cpl_queue == 3'(q) && dma_cpl_status == 3'(status) &&
                            dma_cpl_cookie == exp_cookie && dma_cpl_bytes == 32'(out_bytes), "COMPLETION_CONTENT");
                    require(requests == reads_total && read_pending == 0, "COMPLETION_BEFORE_READ_DRAIN");
                    if (status == 0)
                        require(packet_pos == out_bytes && crc_count == 1 && meta_count == 1,
                                "COMPLETION_BEFORE_OUTPUT_RETIREMENT");
                    if (dma_cpl_ready) begin
                        if (emit_oracle)
                            observed_row[247:168] = {dma_cpl_cookie,dma_cpl_bytes,5'b0,dma_cpl_status,5'b0,dma_cpl_queue};
                        completions++;
                    end
                end
            end
        end
    end

    always @(negedge clk) begin
        rng = rng ^ (rng << 13);
        rng = rng ^ (rng >> 17);
        rng = rng ^ (rng << 5);
        m_axis_tready = rst_n && cancel_phase != 4 && (!random_stalls || rng[1:0] != 0);
        m_crc_ready = rst_n && (!random_stalls || rng[3:2] != 0);
        m_meta_ready = rst_n && (!random_stalls || rng[5:4] != 0);
        dma_cpl_ready = rst_n && cancel_phase != 5 && cancel_phase != 6 &&
                        (!random_stalls || rng[7:6] == 0);
        ctl_ready = rst_n && !suppress_ctl && (!random_stalls || rng[9:8] != 0);
        dma_rd_ready = rst_n && read_pending == 0 && (!random_stalls || rng[11:10] != 0);
        if (!rst_n) dma_rsp_valid = 0;
        if (rst_n && rsp_fire) begin
            if (dma_rsp_last) read_pending = 0;
            else read_offset += LANES;
            dma_rsp_valid = 0;
            response_beat++;
        end
        if (rst_n && read_pending != 0 && !dma_rsp_valid) begin
            if (response_delay != 0) response_delay--;
            else if (!random_stalls || rng[13:12] != 0) begin
                dma_rsp_valid = 1;
                dma_rsp_last = read_offset + LANES >= read_pending;
                dma_rsp_data = 0;
                dma_rsp_keep = 0;
                dma_rsp_error = 0;
                for (int lane = 0; lane < LANES; lane++) begin
                    if (read_offset + lane < read_pending) begin
                        dma_rsp_keep[lane] = 1;
                        dma_rsp_data[8*lane+:8] = mem[request_addr[requests-1] + read_offset + lane];
                    end
                end
                if (fault == 1 && requests == 2+nseg && response_beat == 0) begin
                    dma_rsp_error = 1;
                    dma_rsp_keep = 0;
                    dma_rsp_last = 1;
                end
                if (fault == 2 && requests == 1) begin
                    if (response_beat == 0) begin
                        dma_rsp_keep = 1;
                        dma_rsp_last = 0;
                    end else begin
                        dma_rsp_error = 1;
                        dma_rsp_last = 1;
                        dma_rsp_keep = 0;
                    end
                end
            end
        end
    end

    task automatic reset_dut(input bit mode);
        @(negedge clk); #1;
        rst_n = 0;
        score = 0;
        q_cfg_valid = 0;
        db_valid = 0;
        cfg_valid = 0;
        s_axis_tvalid = 0;
        dma_rsp_valid = 0;
        read_pending = 0;
        suppress_ctl = 0;
        cancel_phase = 0;
        dma_enable = mode;
        for (int j = 0; j < 8; j++) depth[j] = 0;
        repeat (3) @(negedge clk);
        #1; rst_n = 1;
        repeat (3) @(posedge clk);
        #1; require(dma_idle, "RESET_IDLE");
    endtask

    task automatic do_control(input bit config_access, input int queue_id, input int expected_code);
        int held;
        do @(posedge clk); while (config_access ? !q_cfg_ready : !db_ready);
        #1;
        q_cfg_valid = 0;
        db_valid = 0;
        held = 0;
        do begin
            @(posedge clk);
            if (ctl_valid) begin
                require(ctl_queue == 3'(queue_id) && ctl_code == 3'(expected_code), "CONTROL_CODE");
                held++;
                if (held == 3) begin #1; suppress_ctl = 0; end
            end
        end while (!(ctl_valid && ctl_ready));
    endtask

    task automatic configure_ring;
        int size, quantum, rate, burst, code, enabled, address_delta;
        require($fscanf(oracle_fd, "%d %d %d %h %d %d %d %d", q, size, quantum, rate,
                        burst, code, enabled, address_delta) == 8, "FIXTURE_CONFIG");
        @(negedge clk); #1;
        q_cfg_valid = 1;
        q_cfg_id = 3'(q);
        q_cfg_enable = 1'(enabled);
        q_cfg_ring_base = 64'(ring_base(q) + address_delta);
        q_cfg_ring_entries = 9'(size);
        q_cfg_quantum = 16'(quantum);
        q_cfg_rate = 32'(rate);
        q_cfg_burst = 16'(burst);
        suppress_ctl = 1;
        do_control(1, q, code);
        if (code == 0) depth[q] = size;
    endtask

    task automatic doorbell(input int queue_id, input logic [31:0] producer, input int code);
        @(negedge clk); #1;
        db_valid = 1;
        db_queue = 3'(queue_id);
        db_producer = producer;
        suppress_ctl = 1;
        do_control(0, queue_id, code);
    endtask

    task automatic write_le(input int addr, input logic [63:0] val, input int n);
        for (int i = 0; i < n; i++) mem[addr+i] = val[8*i+:8];
    endtask

    task automatic prepare_score;
        packet_pos = 0;
        crc_count = 0;
        meta_count = 0;
        completions = 0;
        requests = 0;
        first_in = 0;
        last_in = 0;
        first_out = 0;
        meta_edge = 0;
        last_response = 0;
        observed_row = 0;
        final_byte_edge = 0;
        assembly_terminal_edge = 0;
        scenario_start = cycle;
        score = 1;
    endtask

    task automatic read_expected;
        require($fscanf(oracle_fd, "%h %h %h %h %h %d %h %h", crc32, crc64, rss, flags,
                        header, rule, action, exp_cookie) == 8, "FIXTURE_RESULT");
        for (int i = 0; i < count; i++)
            require($fscanf(oracle_fd, "%h", data[i]) == 1, "FIXTURE_DATA");
    endtask

    task automatic run_dma;
        int descriptor, sg, sg_pointer, payload_addr, size, offset, expected_queue;
        require($fscanf(oracle_fd, "%d %d %h %h %d %d %d %d %d %d %d", q, slot, produced, input_cookie,
                        declared, count, nseg, status, fault, cancel_phase, expected_queue) == 11, "FIXTURE_DMA");
        require(q == expected_queue, "FIXTURE_QUEUE");
        malformed_keep = 0;
        mismatch = 0;
        out_bytes = status == 0 ? count : 0;
        read_expected();
        descriptor = ring_base(q) + slot*32;
        sg = 'h12000;
        sg_pointer = fault == 3 ? sg + 1 : sg;
        write_le(descriptor, 64'(sg_pointer), 8);
        write_le(descriptor+8, 64'(declared), 4);
        write_le(descriptor+12, 64'(nseg), 4);
        write_le(descriptor+16, 64'(input_cookie), 4);
        write_le(descriptor+20, 0, 8);
        write_le(descriptor+28, 0, 4);
        request_addr[0] = descriptor;
        request_len[0] = 32;
        reads_total = status == 1 || fault == 2 ? 1 :
                      fault == 4 ? 1+nseg : status == 2 ? 1+nseg :
                      fault == 1 ? 2+nseg : 1+2*nseg;
        offset = 0;
        for (int i = 0; i < nseg; i++) begin
            require($fscanf(oracle_fd,"%d",size) == 1, "FIXTURE_SEGMENT");
            payload_addr = 'h15000 + i * 'h2500 + 1 + ((q*7+i*13)%57);
            write_le(sg+i*16, (fault == 4 && i == nseg-1) ? 64'hffffffffffffffff : 64'(payload_addr), 8);
            write_le(sg+i*16+8, 64'(size) + ((fault == 4 && i == nseg-1) ? 64'd1 : 64'd0), 4);
            write_le(sg+i*16+12, 0, 4);
            for (int j = 0; j < size; j++) mem[payload_addr+j] = data[offset+j];
            request_addr[1+i] = sg+i*16;
            request_len[1+i] = 16;
            request_addr[1+nseg+i] = payload_addr;
            request_len[1+nseg+i] = size;
            offset += size;
        end
        require(offset == count, "FIXTURE_SEGMENT_SUM");
        @(negedge clk); #1;
        random_stalls = 1;
        prepare_score();
        doorbell(q, 32'(produced), 0);
        if (cancel_phase == 6) begin
            wait(dma_cpl_valid && !dma_cpl_ready);
            require(depth[q] == 1 && completions == 0, "RETIREMENT_PROBE_GEOMETRY");
            doorbell(q, 32'(produced)+1, 2);
            require(dma_cpl_valid && completions == 0, "EARLY_RING_RETIREMENT");
            @(negedge clk); #1; cancel_phase = 0;
        end
        if (cancel_phase != 0) begin
            case (cancel_phase)
                1, 2, 3: wait (requests == (cancel_phase == 3 ? nseg+2 : cancel_phase) && dma_rsp_ready);
                4: wait (m_axis_tvalid && !m_axis_tready);
                5: wait (dma_cpl_valid && !dma_cpl_ready);
                default: $fatal(1, "FIXTURE_RESET_PHASE");
            endcase
            require(completions == 0, "RESET_BEFORE_RETIREMENT");
            reset_dut(1);
            // Return an old terminal after reset before allowing a new owner.
            @(negedge clk); #1;
            dma_rsp_valid = 1; dma_rsp_last = 1; dma_rsp_keep = '1;
            repeat (3) begin
                @(posedge clk);
                require(!dma_rsp_ready, "STALE_RESPONSE_ACCEPTED");
            end
            @(negedge clk); #1; dma_rsp_valid = 0;
            done_resets++;
        end else begin
            wait (completions == 1);
            @(negedge clk); #1;
            require(dma_idle, "COMPLETION_DID_NOT_RETIRE");
            score = 0;
            if (emit_oracle) begin
                $write("OBSERVED_ORACLE ");
                for (int i=0; i<31; i++) $write("%02x",observed_row[i*8+:8]);
                $write(" payload=");
                for (int i=0; i<packet_pos; i++) $write("%02x",observed_data[i]);
                $display(" reads=%0d",requests);
            end
            if (status == 0) begin
                done_dma++;
                seen[q]++;
                if (slot == depth[q]-1) wraps[q]++;
            end else done_errors++;
        end
        have_row++;
    endtask

    task automatic run_legacy;
        int cursor, n;
        require($fscanf(oracle_fd,"%d %d %d %d",count,strict_timing,mismatch,malformed_keep) == 4,
                "FIXTURE_LEGACY");
        fault = 0;
        status = 0;
        out_bytes = count;
        read_expected();
        @(negedge clk); #1;
        random_stalls = !strict_timing;
        prepare_score();
        cursor = 0;
        while (cursor < count) begin
            @(negedge clk); #1;
            s_axis_tvalid = 1;
            s_axis_tdata = 0;
            s_axis_tkeep = 0;
            n = count - cursor < LANES ? count - cursor : LANES;
            for (int i = 0; i < n; i++) begin
                s_axis_tdata[8*(malformed_keep != 0 && i == 1 ? 2 : i)+:8] = data[cursor+i];
                s_axis_tkeep[malformed_keep != 0 && i == 1 ? 2 : i] = 1;
            end
            s_axis_tlast = cursor + n == count;
            s_check_enable = 3;
            s_expected_crc32c = crc32 ^ ((mismatch & 1) != 0 ? 32'd1 : 32'd0);
            s_expected_crc64_nvme = crc64 ^ ((mismatch & 2) != 0 ? 64'd1 : 64'd0);
            do @(posedge clk); while (!s_axis_tready);
            #1; s_axis_tvalid = 0;
            cursor += n;
        end
        wait (packet_pos == out_bytes && crc_count == 1 && meta_count == 1);
        @(negedge clk); #1;
        if (strict_timing != 0) begin
            require(first_out - first_in == 16, "LEGACY_E15");
            require(meta_edge - last_in == 1197, "METADATA_E1196");
        end
        score = 0;
        done_legacy++;
        have_row++;
    endtask

    task automatic configure_x2;
        require($fscanf(oracle_fd, "%d %d %h %h %h %d %h", cfg_op, cfg_index,
                        cfg_value, cfg_mask, cfg_action, cfg_enable, cfg_rss_key) == 7, "FIXTURE_RULE");
        @(negedge clk); #1;
        cfg_valid = 1;
        do @(posedge clk); while (!cfg_ready);
        #1; cfg_valid = 0;
    endtask

    task automatic simultaneous_controls;
        @(negedge clk); #1;
        q_cfg_valid = 1;
        q_cfg_id = 0;
        q_cfg_enable = 1;
        q_cfg_ring_base = 64'(ring_base(0));
        q_cfg_ring_entries = 1;
        q_cfg_quantum = 1;
        q_cfg_rate = 0;
        q_cfg_burst = 1;
        db_valid = 1;
        db_queue = 0;
        db_producer = 1;
        suppress_ctl = 1;
        @(posedge clk);
        require(q_cfg_ready && !db_ready,"SIMULTANEOUS_CONTROL_PRIORITY");
        #1; q_cfg_valid = 0; db_valid = 0;
        repeat(2) begin
            @(posedge clk);
            require(ctl_valid && ctl_queue == 0 && ctl_code == 0,"SIMULTANEOUS_CONTROL_RESPONSE");
        end
        #1; suppress_ctl = 0;
        do @(posedge clk); while (!ctl_ready);
        @(negedge clk); #1;
        require(!ctl_valid && dma_idle,"SIMULTANEOUS_CONTROL_COUNT");
    endtask

    initial begin
        string stimulus, mode;
        int test_mode, result, qid, code;
        logic [31:0] producer;
        require($value$plusargs("fixture=%s", stimulus) && $value$plusargs("mode=%s",mode) &&
                $value$plusargs("seed=%d", seed), "FIXTURE_PLUSARGS");
        require(mode == "matrix" || mode == "oracle" || mode == "rollover", "FIXTURE_MODE");
        emit_oracle = mode == "oracle";
        rng = 32'(seed);
        random_stalls = 1;
        oracle_fd = $fopen(stimulus, "r");
        require(oracle_fd != 0, "FIXTURE_OPEN");
        require($fscanf(oracle_fd, "%d", test_mode) == 1, "FIXTURE_FORMAT");
        while ($fscanf(oracle_fd, "%d", op) == 1) begin
            row_index++;
            case (op)
                0: begin
                    require($fscanf(oracle_fd,"%d",result) == 1, "FIXTURE_RESET");
                    reset_dut(1'(result));
                end
                1: configure_ring();
                2: run_dma();
                3: run_legacy();
                4: configure_x2();
                5: begin
                    require($fscanf(oracle_fd,"%d %h %d",qid,producer,code) == 3, "FIXTURE_DOORBELL");
                    doorbell(qid, producer, code);
                end
                6: simultaneous_controls();
                default: $fatal(1,"CHECK:FIXTURE_OPCODE");
            endcase
        end
        require($feof(oracle_fd), "FIXTURE_UNREAD");
        if (mode == "matrix") begin
            require(done_dma >= 64 && done_legacy >= 16 && done_errors > 0 && done_resets == 5,
                    "MATRIX_COVERAGE");
            require(wraps[0] >= 2 && wraps[1] >= 2, "PHYSICAL_WRAP_COVERAGE");
            foreach (seen[i]) require(seen[i] >= 8, "QUEUE_COVERAGE");
        end else if (mode == "oracle") begin
            require(done_dma == 3 && done_errors == 1, "ORACLE_COVERAGE");
        end else begin
            require(done_dma == 5 && wraps[0] != 0, "ROLLOVER_COVERAGE");
        end
        $fclose(oracle_fd);
        $display("PASS mode=%s width=%0d max_bytes=%0d max_sg=%0d seed=%0d cycles=%0d dma=%0d legacy=%0d errors=%0d resets=%0d wraps=%0d,%0d",
                 mode, WIDTH, `TB_MAX_BYTES, `TB_MAX_SG, seed, cycle, done_dma, done_legacy, done_errors, done_resets, wraps[0], wraps[1]);
        $finish;
    end

    initial begin
        repeat (5_000_000) @(posedge clk);
        $fatal(1, "CHECK:TESTBENCH_CYCLE_WATCHDOG case=%0d", row_index);
    end
endmodule

module tb_furnace_credit;
    logic clk = 0, rst_n = 0;
    always #5 clk = !clk;
    logic cfg_commit = 0, cfg_commit_enable = 1, decision_allow = 1;
    logic [2:0] cfg_commit_queue = 0;
    logic [15:0] cfg_commit_quantum = 0, cfg_commit_burst = 0;
    logic [31:0] cfg_commit_rate = 0;
    logic [7:0] q_enabled = 0, q_pending = 0, head_valid = 0;
    logic [255:0] head_seq = 0, head_bytes = 0;
    logic [23:0] head_status = 0;
    logic [127:0] q_quantum = 0;
    logic [383:0] scheduler_tokens;
    wire [383:0] token_balance;
    wire grant_valid, decision_busy, scheduler_idle;
    wire [2:0] grant_queue;
    wire [31:0] grant_seq, grant_bytes;
    logic grant_ready = 0, refund_fire = 0, retire_fire = 0, retire_reserved = 1;
    logic [2:0] event_queue = 0;
    logic [31:0] event_seq = 0;
    bit bypass_bucket = 0;
    wire reserve_fire = grant_valid && grant_ready;
    wire [2:0] evt_queue = reserve_fire ? grant_queue : event_queue;
    wire [31:0] evt_seq = reserve_fire ? grant_seq : event_seq;
    wire [31:0] evt_bytes = reserve_fire ? grant_bytes : 32'd0;
    assign scheduler_tokens = bypass_bucket ? '1 : token_balance;
    furnace_drr_scheduler scheduler (.token_balance(scheduler_tokens), .*);
    furnace_token_bucket8 bucket (.*);

    longint unsigned balance[8], cap[8], rate[8], reserved_cost;
    logic [2:0] reserved_queue;
    logic [31:0] reserved_sequence;
    bit reserved, refunded, enabled[8];
    int cycle, refund_witnesses, refill_saturations, held_cycles;
    task automatic require(input bit ok, input string what);
        if (!ok) $fatal(1,"CHECK:%s cycle=%0d",what,cycle);
    endtask

    always @(posedge clk) begin
        cycle++;
        if (!rst_n) begin
            foreach (balance[i]) begin balance[i] = 0; cap[i] = 0; rate[i] = 0; enabled[i] = 0; end
            reserved = 0;
            refunded = 0;
        end else begin
            for (int i = 0; i < 8; i++) begin
                longint unsigned updated;
                if (cfg_commit && cfg_commit_queue == 3'(i)) begin
                    balance[i] = 0;
                    rate[i] = 64'(cfg_commit_rate);
                    cap[i] = 64'(cfg_commit_burst) * 65536;
                    enabled[i] = cfg_commit_enable;
                end else if (enabled[i]) begin
                    updated = balance[i] + rate[i];
                    if (refund_fire && reserved && !refunded && reserved_sequence == evt_seq &&
                        reserved_queue == 3'(i) && evt_queue == 3'(i)) begin
                        updated += reserved_cost;
                        if (updated < cap[i] && reserved_cost > 0) refund_witnesses++;
                    end
                    if (updated > cap[i]) begin
                        updated = cap[i];
                        refill_saturations++;
                    end
                    if (reserve_fire && grant_queue == 3'(i)) begin
                        require(updated >= 64'(grant_bytes)*65536,"REFERENCE_ILLEGAL_RESERVATION");
                        updated -= 64'(grant_bytes)*65536;
                    end
                    balance[i] = updated;
                end
            end
            if (grant_valid && !grant_ready) held_cycles++;
            if (reserve_fire) begin
                reserved_queue = grant_queue;
                reserved_sequence = grant_seq;
                reserved_cost = 64'(grant_bytes)*65536;
                reserved = 1;
                refunded = 0;
            end else if (refund_fire && reserved && reserved_sequence == evt_seq && reserved_queue == evt_queue)
                refunded = 1;
            else if (retire_fire && retire_reserved && reserved && reserved_sequence == evt_seq &&
                     reserved_queue == evt_queue)
                reserved = 0;
        end
        #1;
        foreach (balance[i])
            if (token_balance[48*i+:48] != 48'(balance[i]))
                $fatal(1,"CHECK:TOKEN_ACCOUNTING queue=%0d cycle=%0d got=%h expected=%h",
                       i,cycle,token_balance[48*i+:48],balance[i]);
    end

    task automatic clock_edge;
        @(posedge clk); #2;
    endtask
    task automatic configure(input int queue_id, input int quantum, input int burst, input logic [31:0] rate_value);
        @(negedge clk);
        cfg_commit = 1;
        cfg_commit_queue = 3'(queue_id);
        cfg_commit_quantum = 16'(quantum);
        cfg_commit_burst = 16'(burst);
        cfg_commit_rate = rate_value;
        q_enabled[queue_id] = 1;
        q_quantum[16*queue_id+:16] = 16'(quantum);
        clock_edge();
        @(negedge clk); cfg_commit = 0;
    endtask
    task automatic clear;
        @(negedge clk); rst_n = 0; q_enabled = 0; q_pending = 0; head_valid = 0;
        repeat(2) @(negedge clk);
        rst_n = 1;
    endtask
    task automatic get_grant(input int expected_queue, input logic [31:0] sequence_id);
        for (int i=0;i<200; i++) begin
            if (grant_valid) begin
                require(grant_queue == 3'(expected_queue) && grant_seq == sequence_id,"DRR_VISIT_OR_DEBIT");
                return;
            end
            clock_edge();
        end
        require(0,"DRR_EXPECTED_GRANT");
    endtask
    task automatic reserve;
        @(negedge clk); grant_ready = 1;
        clock_edge();
        @(negedge clk); grant_ready = 0;
    endtask
    task automatic disposition(input int queue_id,input logic [31:0] sequence_id,input bit refund);
        @(negedge clk);
        event_queue=3'(queue_id);
        event_seq=sequence_id;
        refund_fire=refund;
        retire_fire=!refund;
        clock_edge();
        @(negedge clk); refund_fire=0; retire_fire=0;
    endtask

    initial begin
        clear();
        configure(1,3,200,32'h00040000);
        configure(0,3,200,32'h00040000);
        head_valid=3; q_pending=3; head_bytes[63:0]={32'd2,32'd2};
        clock_edge(); require(!decision_busy && !grant_valid,"DRR_VISIT_BEFORE_E0");
        clock_edge(); require(decision_busy && !grant_valid,"DRR_E0_SNAPSHOT");
        clock_edge(); require(decision_busy && !grant_valid,"DRR_E1_COMPARE");
        clock_edge(); require(grant_valid && grant_queue==0 && grant_bytes==2,"DRR_E2_GRANT");
        repeat(4) begin
            clock_edge(); require(grant_valid && grant_queue==0 && grant_bytes==2,"DRR_GRANT_STALL");
        end
        reserve();
        head_seq[31:0]=1;
        disposition(0,0,0);
        get_grant(1,0);
        reserve();
        disposition(1,1,1); // Not the held sequence.
        disposition(1,0,1);
        disposition(1,0,1); // An already settled reservation.
        q_pending[1]=0;
        disposition(1,0,0);

        clear();
        configure(1,3,200,32'h00040000);
        configure(0,3,200,32'h00010000);
        head_valid=3; q_pending=3; head_bytes[63:0]={32'd2,32'd2}; head_seq=0;
        clock_edge();
        clock_edge(); require(token_balance[47:0] == 48'd131072 && !grant_valid,"PRE_EDGE_TOKEN_FIXTURE");
        clock_edge();
        clock_edge(); require(!grant_valid,"PRE_EDGE_TOKEN_ELIGIBILITY");
        get_grant(1,0);

        clear();
        for (int q=7; q>=0; q--) configure(q,1,128,32'h00040000);
        head_valid='1; q_pending='1; head_seq=0;
        for (int q=0; q<8; q++) head_bytes[q*32+:32]=1;
        for (int round=0; round<2; round++) begin
            for (int q=0; q<8; q++) begin
                get_grant(q,32'(round));
                reserve();
                if (round == 0) head_seq[q*32+:32]=1;
                else q_pending[q]=0;
                disposition(q,32'(round),0);
            end
        end
        require(scheduler_idle,"DRR_EIGHT_QUEUE_RETIREMENT");

        clear();
        configure(0,65534,65535,32'hfff00000);
        bypass_bucket=1;
        head_valid=1; q_pending=1; head_bytes[31:0]=32'hffffffff;
        for (int i=0; i<1_000_000 && !grant_valid; i++) clock_edge();
        require(grant_valid && grant_queue==0 && grant_bytes==32'hffffffff,"DRR_SATURATING_DEFICIT");
        require(refund_witnesses==1 && refill_saturations>0 && held_cycles>=4,"CREDIT_WITNESSES");
        $display("PASS credit cycles=%0d nonvacuous_refunds=%0d saturated_refills=%0d held_grant_cycles=%0d",
                 cycle,refund_witnesses,refill_saturations,held_cycles);
        $finish;
    end
endmodule
