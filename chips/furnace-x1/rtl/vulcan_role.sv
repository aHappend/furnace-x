`default_nettype none

module vulcan_role (
    input wire clk, reset,
    input wire reg_read, reg_write,
    input wire [17:0] reg_addr,
    input wire [63:0] reg_wdata,
    output reg [63:0] reg_rdata,
    output reg reg_rvalid,
    output wire [31:0] role_id, role_version, role_status,

    input wire ddr_clk, ddr_reset,
    input wire amm_ready,
    output wire amm_read, amm_write,
    output wire [25:0] amm_address,
    input wire [511:0] amm_readdata,
    output wire [511:0] amm_writedata,
    output wire [6:0] amm_burstcount,
    output wire [63:0] amm_byteenable,
    input wire amm_readdatavalid,

    output wire dma_cmd_valid, dma_cmd_write,
    input wire dma_cmd_ready,
    output wire [63:0] dma_cmd_addr,
    output wire [25:0] dma_cmd_bytes,
    input wire dma_cpl_valid, dma_cpl_error, dma_abort,
    output wire dma_cpl_ready,
    output wire dma_tx_valid, dma_tx_last,
    input wire dma_tx_ready,
    output wire [127:0] dma_tx_data,
    output wire [15:0] dma_tx_keep,
    input wire dma_rx_valid, dma_rx_last,
    output wire dma_rx_ready,
    input wire [127:0] dma_rx_data,
    input wire [15:0] dma_rx_keep
);
    localparam [63:0] MAGIC = 64'h4655_524E_4143_5831;
    localparam [31:0] ROLE_ID = 32'h0002_4658, ROLE_VERSION = 32'h0002_0000;
    localparam [31:0] ERROR_BUSY = 1, ERROR_ALIGNMENT = 2,
        ERROR_HOST_RANGE = 3, ERROR_SCRATCH_RANGE = 4,
        ERROR_OVERLAP = 5, ERROR_PCIE = 6, ERROR_DDR = 7, ERROR_CORE = 8;
    // Bank A exposes 25 64-byte word address bits in the 26-bit shell container.
    localparam integer DDR_BYTE_ADDRESS_BITS = 25 + 6;

    typedef enum logic [3:0] {
        IDLE, FETCH, FETCH_WAIT, DDR_WRITE, DDR_WRITE_WAIT, DDR_READ, DDR_READ_WAIT,
        FEED, DRAIN, RETURN, RETURN_WAIT, CHUNK_DONE, FINISH, FAILED
    } state_t;
    state_t state;
    reg packet_active;
    reg done_sticky, error_sticky, result_valid;
    reg [31:0] cfg_length;
    reg [26:0] cfg_last_word_offset;
    reg [63:0] cfg_source, cfg_destination, cfg_scratch;
    reg [1:0] cfg_check, check_q;
    reg [31:0] cfg_expected32, expected32_q, actual32;
    reg [63:0] cfg_expected64, expected64_q, actual64;
    reg [63:0] source_q, destination_q;
    reg [25:0] scratch_q;
    reg [31:0] remaining;
    reg [6:0] chunk_bytes;
    reg upper_half;
    reg [511:0] incoming_q, readback_q, payload_q;
    reg [2:0] result_flags;
    reg [63:0] cycles;
    reg [31:0] completed_bytes, ddr_reads, ddr_writes, pcie_inputs, pcie_outputs;
    reg [31:0] error_code, completed_sequence;

    wire pcie_available, pcie_idle, pcie_response, pcie_error;
    wire ddr_available, ddr_idle, ddr_response, ddr_ready_sync;
    wire diagnostic_active;
    wire busy = state != IDLE || diagnostic_active || !pcie_idle || !ddr_idle;
    wire transports_up = pcie_available && ddr_available;
    wire empty_job = chunk_bytes == 0;
    wire final_chunk = remaining <= 32'd64;
    wire [31:0] next_remaining = remaining - 32'd64;
    wire [63:0] chunk_mask = 64'hffff_ffff_ffff_ffff >> (7'd64 - chunk_bytes);
    wire [59:0] source_last_word = {1'b0, cfg_source[63:5]} + {33'b0, cfg_last_word_offset};
    wire [59:0] dest_last_word = {1'b0, cfg_destination[63:5]} + {33'b0, cfg_last_word_offset};
    wire bad_alignment = (|cfg_source[4:0]) || (|cfg_destination[4:0]) || (|cfg_scratch[5:0]);
    wire bad_host_range = cfg_length != 0 && (source_last_word[59] || dest_last_word[59]);
    wire bad_scratch_range = |cfg_scratch[63:DDR_BYTE_ADDRESS_BITS];
    wire bad_overlap = cfg_length != 0 && cfg_destination[63:5] > cfg_source[63:5] &&
                       {1'b0, cfg_destination[63:5]} <= source_last_word;

    assign role_id = ROLE_ID;
    assign role_version = ROLE_VERSION;
    assign role_status = {28'b0, result_valid, error_sticky, done_sticky, busy};

    wire pcie_request = transports_up && (state == FETCH || state == RETURN);
    wire pcie_write = state == RETURN;
    wire [63:0] pcie_base = pcie_write ? destination_q : source_q;
    wire [63:0] pcie_address = {pcie_base[63:5] + {58'b0, upper_half}, 5'b0};
    wire [255:0] pcie_read_data;
    furnace_dma32 pcie_transport (
        .clk(clk), .reset(reset),
        .request(pcie_request), .write(pcie_write), .address(pcie_address),
        .write_data(upper_half ? payload_q[511:256] : payload_q[255:0]),
        .available(pcie_available), .idle(pcie_idle),
        .response(pcie_response), .transfer_error(pcie_error), .read_data(pcie_read_data),
        .cmd_valid(dma_cmd_valid), .cmd_write(dma_cmd_write), .cmd_ready(dma_cmd_ready),
        .cmd_addr(dma_cmd_addr), .cmd_bytes(dma_cmd_bytes),
        .cpl_valid(dma_cpl_valid), .cpl_error(dma_cpl_error),
        .cpl_ready(dma_cpl_ready), .abort(dma_abort),
        .tx_valid(dma_tx_valid), .tx_last(dma_tx_last), .tx_ready(dma_tx_ready),
        .tx_data(dma_tx_data), .tx_keep(dma_tx_keep),
        .rx_valid(dma_rx_valid), .rx_last(dma_rx_last), .rx_ready(dma_rx_ready),
        .rx_data(dma_rx_data), .rx_keep(dma_rx_keep)
    );

    wire ddr_request = transports_up && (state == DDR_WRITE || state == DDR_READ);
    wire ddr_write = state == DDR_WRITE;
    wire [511:0] ddr_read_data;
    furnace_ddr_mailbox ddr_mailbox (
        .clk(clk), .reset(reset),
        .request(ddr_request), .write(ddr_write), .address(scratch_q),
        .write_data(incoming_q), .byte_enable(ddr_write ? chunk_mask : 64'hffff_ffff_ffff_ffff),
        .available(ddr_available), .idle(ddr_idle), .ready_sync(ddr_ready_sync),
        .response(ddr_response), .read_data(ddr_read_data),
        .ddr_clk(ddr_clk), .ddr_reset(ddr_reset), .amm_ready(amm_ready),
        .amm_read(amm_read), .amm_write(amm_write), .amm_address(amm_address),
        .amm_readdata(amm_readdata), .amm_writedata(amm_writedata),
        .amm_burstcount(amm_burstcount), .amm_byteenable(amm_byteenable),
        .amm_readdatavalid(amm_readdatavalid)
    );

    wire core_in_ready, core_out_valid, core_out_last, core_crc_valid;
    wire [511:0] core_output;
    wire [63:0] core_out_keep;
    wire [31:0] core_crc32;
    wire [63:0] core_crc64;
    wire [1:0] core_mismatch;
    wire core_protocol_error;
    wire diagnostic_valid, diagnostic_last, diagnostic_out_ready, diagnostic_crc_ready;
    wire [511:0] diagnostic_data;
    wire [63:0] diagnostic_keep, diagnostic_expected64, diagnostic_rddata;
    wire [1:0] diagnostic_check;
    wire [31:0] diagnostic_expected32;
    wire core_out_ready = diagnostic_active ? diagnostic_out_ready : state == DRAIN;
    wire core_crc_ready = diagnostic_active ? diagnostic_crc_ready :
                          packet_active && state != FAILED && !result_valid;
    wire packet_rst_n = !reset && (packet_active || diagnostic_active);

    furnace_core_access #(.DATA_WIDTH(512)) public_core_access (
        .clk(clk), .rst_n(!reset), .start_allowed(!busy),
        .write(reg_write), .address(reg_addr), .writedata(reg_wdata), .readdata(diagnostic_rddata),
        .active(diagnostic_active), .input_valid(diagnostic_valid), .input_ready(core_in_ready),
        .input_data(diagnostic_data), .input_keep(diagnostic_keep), .input_last(diagnostic_last),
        .check_enable(diagnostic_check), .expected32(diagnostic_expected32),
        .expected64(diagnostic_expected64),
        .output_valid(core_out_valid), .output_ready(diagnostic_out_ready), .output_data(core_output),
        .output_keep(core_out_keep), .output_last(core_out_last),
        .crc_valid(core_crc_valid), .crc_ready(diagnostic_crc_ready),
        .crc32(core_crc32), .crc64(core_crc64), .mismatch(core_mismatch),
        .protocol_error(core_protocol_error)
    );
    furnace_x1_top #(.DATA_WIDTH(512)) u_furnace_x1_top (
        .clk(clk), .rst_n(packet_rst_n),
        .s_axis_tdata(diagnostic_active ? diagnostic_data : readback_q),
        .s_axis_tkeep(diagnostic_active ? diagnostic_keep : chunk_mask),
        .s_axis_tvalid(diagnostic_active ? diagnostic_valid : state == FEED),
        .s_axis_tlast(diagnostic_active ? diagnostic_last : final_chunk), .s_axis_tready(core_in_ready),
        .s_check_enable(diagnostic_active ? diagnostic_check : check_q),
        .s_expected_crc32c(diagnostic_active ? diagnostic_expected32 : expected32_q),
        .s_expected_crc64_nvme(diagnostic_active ? diagnostic_expected64 : expected64_q),
        .m_axis_tdata(core_output), .m_axis_tkeep(core_out_keep),
        .m_axis_tvalid(core_out_valid), .m_axis_tlast(core_out_last), .m_axis_tready(core_out_ready),
        .m_crc_valid(core_crc_valid), .m_crc_ready(core_crc_ready),
        .m_crc32c(core_crc32), .m_crc64_nvme(core_crc64), .m_crc_mismatch(core_mismatch),
        .m_crc_protocol_error(core_protocol_error)
    );

    always @(posedge clk) begin
        reg_rvalid <= !reset && reg_read;
        reg_rdata <= 0;
        if (!reset && reg_read) begin
            case (reg_addr)
                0: reg_rdata <= MAGIC;
                1: reg_rdata <= {32'b0, ROLE_VERSION};
                2: reg_rdata <= {32'b0, ROLE_ID};
                3: reg_rdata <= {32'b0, role_status};
                5: reg_rdata <= {32'b0, cfg_length};
                6: reg_rdata <= cfg_source;
                7: reg_rdata <= cfg_destination;
                8: reg_rdata <= cfg_scratch;
                9: reg_rdata <= {62'b0, cfg_check};
                10: reg_rdata <= {32'b0, cfg_expected32};
                11: reg_rdata <= cfg_expected64;
                12: reg_rdata <= {32'b0, actual32};
                13: reg_rdata <= actual64;
                14: reg_rdata <= {61'b0, result_flags};
                15: reg_rdata <= cycles;
                16: reg_rdata <= {32'b0, completed_bytes};
                17: reg_rdata <= {32'b0, ddr_reads};
                18: reg_rdata <= {32'b0, ddr_writes};
                19: reg_rdata <= {32'b0, pcie_inputs};
                20: reg_rdata <= {32'b0, pcie_outputs};
                21: reg_rdata <= {32'b0, error_code};
                22: reg_rdata <= {32'b0, completed_sequence};
                23: reg_rdata <= {61'b0, ddr_ready_sync, ddr_available, pcie_available};
                default: reg_rdata <= diagnostic_rddata;
            endcase
        end
    end

    always @(posedge clk) begin
        if (reset) begin
            state <= IDLE;
            packet_active <= 0;
            done_sticky <= 0;
            error_sticky <= 0;
            result_valid <= 0;
            cfg_length <= 0;
            cfg_last_word_offset <= 0;
            cfg_source <= 0;
            cfg_destination <= 0;
            cfg_scratch <= 0;
            cfg_check <= 0;
            cfg_expected32 <= 0;
            cfg_expected64 <= 0;
            source_q <= 0;
            destination_q <= 0;
            scratch_q <= 0;
            check_q <= 0;
            expected32_q <= 0;
            expected64_q <= 0;
            remaining <= 0;
            chunk_bytes <= 0;
            upper_half <= 0;
            incoming_q <= 0;
            readback_q <= 0;
            payload_q <= 0;
            actual32 <= 0;
            actual64 <= 0;
            result_flags <= 0;
            cycles <= 0;
            completed_bytes <= 0;
            ddr_reads <= 0;
            ddr_writes <= 0;
            pcie_inputs <= 0;
            pcie_outputs <= 0;
            error_code <= 0;
            completed_sequence <= 0;
        end else begin
            if (state != IDLE)
                cycles <= cycles + 1'b1;
            if (!diagnostic_active && core_crc_valid && core_crc_ready) begin
                actual32 <= core_crc32;
                actual64 <= core_crc64;
                result_flags <= {core_protocol_error, core_mismatch};
                result_valid <= 1'b1;
                if (core_protocol_error || |core_mismatch) begin
                    error_sticky <= 1'b1;
                    error_code <= ERROR_CORE;
                end
            end
            if (reg_write) begin
                case (reg_addr)
                    5: begin
                        cfg_length <= reg_wdata[31:0];
                        // Index of the last padded 32-byte word; ignored for zero length.
                        cfg_last_word_offset <= reg_wdata[31:5] - {26'b0, !(|reg_wdata[4:0])};
                    end
                    6: cfg_source <= reg_wdata;
                    7: cfg_destination <= reg_wdata;
                    8: cfg_scratch <= reg_wdata;
                    9: cfg_check <= reg_wdata[1:0];
                    10: cfg_expected32 <= reg_wdata[31:0];
                    11: cfg_expected64 <= reg_wdata;
                    4: begin
                        if (reg_wdata[0]) begin
                            if (busy || bad_alignment || bad_host_range ||
                                bad_scratch_range || bad_overlap) begin
                                error_sticky <= 1'b1;
                                if (busy)
                                    error_code <= ERROR_BUSY;
                                else if (bad_alignment)
                                    error_code <= ERROR_ALIGNMENT;
                                else if (bad_host_range)
                                    error_code <= ERROR_HOST_RANGE;
                                else if (bad_scratch_range)
                                    error_code <= ERROR_SCRATCH_RANGE;
                                else
                                    error_code <= ERROR_OVERLAP;
                            end else begin
                                packet_active <= 1'b1;
                                source_q <= cfg_source;
                                destination_q <= cfg_destination;
                                scratch_q <= {1'b0, cfg_scratch[DDR_BYTE_ADDRESS_BITS-1:6]};
                                check_q <= cfg_check;
                                expected32_q <= cfg_expected32;
                                expected64_q <= cfg_expected64;
                                remaining <= cfg_length;
                                chunk_bytes <= cfg_length > 64 ? 7'd64 : cfg_length[6:0];
                                upper_half <= 0;
                                readback_q <= 0;
                                done_sticky <= 0;
                                error_sticky <= 0;
                                result_valid <= 0;
                                actual32 <= 0;
                                actual64 <= 0;
                                result_flags <= 0;
                                cycles <= 0;
                                completed_bytes <= 0;
                                ddr_reads <= 0;
                                ddr_writes <= 0;
                                pcie_inputs <= 0;
                                pcie_outputs <= 0;
                                error_code <= 0;
                                state <= cfg_length == 0 ? FEED : FETCH;
                            end
                        end else if (reg_wdata[1] && !busy) begin
                            done_sticky <= 0;
                            error_sticky <= 0;
                            error_code <= 0;
                        end
                    end
                    default: begin end
                endcase
            end
            case (state)
                IDLE: begin end
                FETCH: if (pcie_request && pcie_idle)
                    state <= FETCH_WAIT;
                FETCH_WAIT: if (pcie_response && !pcie_error) begin
                    pcie_inputs <= pcie_inputs + 1'b1;
                    if (upper_half)
                        incoming_q[511:256] <= pcie_read_data;
                    else
                        incoming_q <= {256'b0, pcie_read_data};
                    upper_half <= !upper_half && chunk_bytes > 32;
                    state <= !upper_half && chunk_bytes > 32 ? FETCH : DDR_WRITE;
                end
                DDR_WRITE: if (ddr_request && ddr_idle)
                    state <= DDR_WRITE_WAIT;
                DDR_WRITE_WAIT: if (ddr_response) begin
                    ddr_writes <= ddr_writes + 1'b1;
                    state <= DDR_READ;
                end
                DDR_READ: if (ddr_request && ddr_idle)
                    state <= DDR_READ_WAIT;
                DDR_READ_WAIT: if (ddr_response) begin
                    ddr_reads <= ddr_reads + 1'b1;
                    readback_q <= ddr_read_data;
                    state <= FEED;
                end
                FEED: if (core_in_ready)
                    state <= DRAIN;
                DRAIN: if (core_out_valid) begin
                    for (int lane = 0; lane < 64; lane++)
                        payload_q[lane*8 +: 8] <= core_out_keep[lane] ? core_output[lane*8 +: 8] : 8'b0;
                    state <= empty_job ? FINISH : RETURN;
                end
                RETURN: if (pcie_request && pcie_idle)
                    state <= RETURN_WAIT;
                RETURN_WAIT: if (pcie_response && !pcie_error) begin
                    pcie_outputs <= pcie_outputs + 1'b1;
                    upper_half <= !upper_half && chunk_bytes > 32;
                    state <= !upper_half && chunk_bytes > 32 ? RETURN : CHUNK_DONE;
                end
                CHUNK_DONE: begin
                    completed_bytes <= completed_bytes + {25'b0, chunk_bytes};
                    if (final_chunk)
                        state <= FINISH;
                    else begin
                        remaining <= next_remaining;
                        source_q <= source_q + 64'd64;
                        destination_q <= destination_q + 64'd64;
                        chunk_bytes <= next_remaining > 64 ? 7'd64 : next_remaining[6:0];
                        state <= FETCH;
                    end
                end
                FINISH: if (result_valid && (empty_job || (pcie_idle && ddr_idle))) begin
                    packet_active <= 0;
                    done_sticky <= 1'b1;
                    completed_sequence <= completed_sequence + 1'b1;
                    state <= IDLE;
                end
                FAILED: if (pcie_idle && ddr_idle) begin
                    completed_sequence <= completed_sequence + 1'b1;
                    state <= IDLE;
                end
                default: begin
                    packet_active <= 0;
                    done_sticky <= 1'b1;
                    error_sticky <= 1'b1;
                    error_code <= ERROR_CORE;
                    state <= FAILED;
                end
            endcase
            // Interface owners keep draining when the other link fails; no
            // later descriptor can use either until both report idle again.
            if (packet_active && !empty_job && (!transports_up || pcie_error)) begin
                state <= FAILED;
                packet_active <= 0;
                done_sticky <= 1'b1;
                error_sticky <= 1'b1;
                result_valid <= 1'b0;
                actual32 <= 0;
                actual64 <= 0;
                result_flags <= 0;
                error_code <= !pcie_available || pcie_error ? ERROR_PCIE : ERROR_DDR;
            end
        end
    end
endmodule

`default_nettype wire
