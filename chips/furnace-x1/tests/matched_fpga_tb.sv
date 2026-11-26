`timescale 1ns/1ps
module matched_fpga_tb;
    localparam int BEATS = `NUM_BEATS;
    localparam int PACKETS = `NUM_PACKETS;
    localparam int LOGICAL_BYTES = `NUM_BYTES;
    // The admitted no-stall transfer latency also bounds a silent pipeline.
    localparam int PIPELINE_CYCLES = 16;

    bit clk = 0, rst_n = 0;
    always #5 clk = !clk;
    logic [511:0] s_data, p_data;
    logic [63:0] s_keep, p_keep, e64, c64;
    logic [31:0] e32, c32;
    logic [1:0] enable, mismatch;
    logic s_valid, s_ready, s_last, p_valid, p_last, c_valid, protocol_error;
    furnace_x1_top #(.DATA_WIDTH(512)) dut (
        .clk(clk), .rst_n(rst_n), .s_axis_tdata(s_data), .s_axis_tkeep(s_keep),
        .s_axis_tvalid(s_valid), .s_axis_tready(s_ready), .s_axis_tlast(s_last),
        .s_check_enable(enable), .s_expected_crc32c(e32), .s_expected_crc64_nvme(e64),
        .m_axis_tdata(p_data), .m_axis_tkeep(p_keep), .m_axis_tvalid(p_valid),
        .m_axis_tready(1'b1), .m_axis_tlast(p_last), .m_crc_valid(c_valid),
        .m_crc_ready(1'b1), .m_crc32c(c32), .m_crc64_nvme(c64),
        .m_crc_mismatch(mismatch), .m_crc_protocol_error(protocol_error)
    );

    typedef struct packed {
        logic [511:0] data;
        logic [63:0] keep;
        logic last;
        logic [1:0] check_enable;
        logic [31:0] expect32;
        logic [63:0] expect64;
    } beat_t;
    typedef struct packed {
        int end_beat;
        int length;
        logic [31:0] crc32;
        logic [63:0] crc64;
        logic [1:0] flags;
    } answer_t;
    beat_t beats[BEATS];
    answer_t answers[PACKETS];

    task automatic load_vectors;
        int fd, end_beat, length;
        logic [511:0] data;
        logic [63:0] keep, expect64, crc64;
        logic [31:0] expect32, crc32;
        logic [1:0] check_enable, flags;
        logic last;
        fd = $fopen("matched_beats.txt", "r");
        if (fd == 0) $fatal(1, "MATCHED_FPGA_ASSERT BEAT_FIXTURE_OPEN");
        for (int i = 0; i < BEATS; i++) begin
            if ($fscanf(fd, "%h %h %h %h %h %h", data, keep, last, check_enable, expect32, expect64) != 6)
                $fatal(1, "MATCHED_FPGA_ASSERT BEAT_FIXTURE_FORMAT beat=%0d", i);
            beats[i] = {data, keep, last, check_enable, expect32, expect64};
        end
        $fclose(fd);
        fd = $fopen("matched_results.txt", "r");
        if (fd == 0) $fatal(1, "MATCHED_FPGA_ASSERT RESULT_FIXTURE_OPEN");
        for (int i = 0; i < PACKETS; i++) begin
            if ($fscanf(fd, "%d %d %h %h %h", end_beat, length, crc32, crc64, flags) != 5)
                $fatal(1, "MATCHED_FPGA_ASSERT RESULT_FIXTURE_FORMAT packet=%0d", i);
            answers[i] = {end_beat, length, crc32, crc64, flags};
        end
        $fclose(fd);
    endtask

    task automatic run_batch(input int sample);
        int sent, forwarded, payload_packets, results, packet_bytes, byte_count;
        int first_input, last_input, last_payload, last_result, cycle, last_progress;
        beat_t beat;
        answer_t answer;
        sent = 0;
        forwarded = 0;
        payload_packets = 0;
        results = 0;
        packet_bytes = 0;
        byte_count = 0;
        first_input = -1;
        last_input = -1;
        last_payload = -1;
        last_result = -1;
        last_progress = -1;
        for (cycle = 0; sent < BEATS || forwarded < BEATS || results < PACKETS; cycle++) begin
            @(negedge clk);
            s_valid = sent < BEATS;
            if (s_valid) begin
                beat = beats[sent];
                {s_data, s_keep, s_last, enable, e32, e64} = beat;
            end
            @(posedge clk);
            if (s_valid && s_ready) begin
                if (sent == 0) first_input = cycle;
                last_input = cycle;
                last_progress = cycle;
                sent++;
            end
            if (p_valid) begin
                if (forwarded >= sent || payload_packets >= PACKETS)
                    $fatal(1, "MATCHED_FPGA_ASSERT EXTRA_PAYLOAD sample=%0d edge=%0d beat=%0d sent=%0d",
                           sample, cycle, forwarded, sent);
                beat = beats[forwarded];
                if ({p_data, p_keep, p_last} !== {beat.data, beat.keep, beat.last})
                    $fatal(1, "MATCHED_FPGA_ASSERT PAYLOAD sample=%0d edge=%0d packet=%0d beat=%0d actual=%h expected=%h",
                           sample, cycle, payload_packets, forwarded,
                           {p_data, p_keep, p_last}, {beat.data, beat.keep, beat.last});
                forwarded++;
                packet_bytes += $countones(p_keep);
                if (p_last) begin
                    answer = answers[payload_packets];
                    if (packet_bytes != answer.length || forwarded != answer.end_beat)
                        $fatal(1, "MATCHED_FPGA_ASSERT BYTE_COUNT sample=%0d packet=%0d actual=%0d expected=%0d end_beat=%0d expected_end=%0d",
                               sample, payload_packets, packet_bytes, answer.length, forwarded, answer.end_beat);
                    byte_count += packet_bytes;
                    packet_bytes = 0;
                    payload_packets++;
                end
                last_payload = cycle;
                last_progress = cycle;
            end
            if (c_valid) begin
                if (results >= PACKETS || sent < answers[results].end_beat)
                    $fatal(1, "MATCHED_FPGA_ASSERT EXTRA_OR_EARLY_CRC sample=%0d edge=%0d packet=%0d sent=%0d",
                           sample, cycle, results, sent);
                answer = answers[results];
                if ({c32, c64, mismatch, protocol_error} !== {answer.crc32, answer.crc64, answer.flags, 1'b0})
                    $fatal(1, "MATCHED_FPGA_ASSERT CRC_OR_FLAGS sample=%0d edge=%0d packet=%0d actual=%h expected=%h",
                           sample, cycle, results, {c32, c64, mismatch, protocol_error},
                           {answer.crc32, answer.crc64, answer.flags, 1'b0});
                results++;
                last_result = cycle;
                last_progress = cycle;
            end
            if (cycle - last_progress > PIPELINE_CYCLES)
                $fatal(1, "MATCHED_FPGA_ASSERT NO_PROGRESS sample=%0d edge=%0d sent=%0d payload=%0d crc=%0d",
                       sample, cycle, sent, forwarded, results);
        end
        if (payload_packets != PACKETS || byte_count != LOGICAL_BYTES || packet_bytes != 0)
            $fatal(1, "MATCHED_FPGA_ASSERT BATCH_TOTAL sample=%0d packets=%0d bytes=%0d",
                   sample, payload_packets, byte_count);

        @(negedge clk);
        s_valid = 0;
        repeat (PIPELINE_CYCLES) begin
            @(posedge clk);
            if (p_valid || c_valid)
                $fatal(1, "MATCHED_FPGA_ASSERT OUTPUT_AFTER_DRAIN sample=%0d payload=%b crc=%b",
                       sample, p_valid, c_valid);
        end
        $display("MATCHED_FPGA_SAMPLE %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",
                 sample, first_input, last_input, last_payload, last_result, sent, forwarded,
                 payload_packets, results, byte_count);
    endtask

    initial begin
        s_valid = 0;
        load_vectors();
        repeat (4) @(negedge clk);
        rst_n = 1;
        for (int sample = -`NUM_WARMUP; sample < `NUM_REPEATS; sample++)
            run_batch(sample);
        $display("MATCHED_FPGA_PASS");
        $finish;
    end
endmodule
