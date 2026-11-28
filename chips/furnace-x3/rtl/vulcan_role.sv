`default_nettype none

// SoftReg ABI (64-bit word indices; byte lanes are little endian).
//  0 magic; 1 {version,id}; 2 status: busy/done/error/result_valid at [3:0]
//      (busy is bit 0). Reads return valid on the next role edge.
//  3 command (write): 1 read memory, 2 write memory, 3 configure queue,
//      4 post producer and execute, 5 commit X2 configuration.
//  4 memory byte address; 5 byte count [6:0] (1..64), PCIe select [8].
//      Select also applies to the whole descriptor/SG/payload address space
//      of command 4. DDR is default. It covers byte addresses [0, 0x80000000).
//  6/7 PCIe approved buffer inclusive base and exclusive end, both
//      32-byte aligned. PCIe staging writes start at a 32-byte boundary;
//      DWORD tail padding is zero and lies within that owned window.
//  8..15 staging bytes 0..63, low qword first; unused read lanes return zero.
// 16 descriptor ring base; 17 {16'b0,burst[15:0],quantum[15:0],3'b0,
//      entries[8:0],enable,queue[2:0]}; 18 rate [31:0] in Q16.16 bytes/clock.
// 19 producer sequence [31:0], using queue [2:0] of word 17.
// 20 write 1 to release a valid result, including during a batch. Read
//      each result before ACK. A batch stalls at the next completion if full.
// 21 cycles spent on the current/last accepted command at clk_100.
// 22 {error_code,finished_sequence}, both u32. The sequence increments once
//      per accepted command, even when it fails; rejected writes don't advance it.
// 23 control response {queue,code} at [5:3],[2:0].
// 24 CRC32C; 25 CRC64/NVMe; 26 {RSS hash,metadata bytes}, both u32.
// 27 {40'b0,status:u8,queue:u8,flags:u8}, flags [3:0] are rule hit,
//      RSS valid, unsupported and malformed, respectively from MSB to LSB.
// 28 {cookie,completion bytes}, both u32; 29 {action:u32,26'b0,rule index}.
// 30 X2 config: index [5:0], op [7:6] (0 rule,1 RSS key,2 clear,3 default
//      action), enable [8], action [63:32]. Use staging for mask or RSS key
//      (key in [327:0]) and words 40..47 for rule value.
// 31 DDR/PCIe availability at bits 0/1. 32..39 result header, low qword first.
// Staging and new commands are rejected while busy. An accepted command
// clears done/error. Use the finished sequence to distinguish new activity.
// Errors 1..7: busy, invalid command, memory access, transport unavailable,
// queue control rejection, failed descriptor, occupied completion mailbox.
// A transport reset/fault cancels active work and resets core configuration.
// The role consumes the echoed payload internally; the host reads metadata,
// CRCs and completion from the result mailbox.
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
    localparam [63:0] MAGIC = 64'h4655_524E_4143_4558;
    localparam [31:0] ROLE_ID = 32'h4658_3033, ROLE_VERSION = 32'h0002_0000;
    localparam [31:0] ERROR_BUSY = 1, ERROR_COMMAND = 2, ERROR_MEMORY = 3,
                      ERROR_TRANSPORT_LOST = 4, ERROR_QUEUE_CONTROL = 5,
                      ERROR_DESCRIPTOR = 6, ERROR_RESULT_FULL = 7;
    typedef enum logic [3:0] {
        IDLE, MEM_SEND, MEM_WAIT, CFG_SEND, CFG_WAIT, DB_SEND, DB_WAIT, RUN, X2_CONFIG
    } state_t;
    state_t state;
    reg core_reset_q = 1;
    reg done_sticky, error_sticky, result_valid, mmio_write;
    reg [63:0] memory_addr, pcie_base, pcie_limit, ring_base, cycles;
    reg [511:0] staging, rule_value;
    reg [8:0] memory_config;
    reg [47:0] queue_config;
    reg [31:0] queue_rate, producer, finished_sequence, error_code;
    reg [63:0] x2_config;
    reg [5:0] control_result;

    reg [31:0] pending_crc32, pending_meta_bytes, pending_hash, pending_action;
    reg [63:0] pending_crc64;
    reg [511:0] pending_header;
    reg [5:0] pending_rule_index;
    reg [3:0] pending_flags;
    reg [31:0] result_crc32, result_meta_bytes, result_hash, result_action;
    reg [63:0] result_crc64, result_completion;
    reg [511:0] result_header;
    reg [5:0] result_rule_index;
    reg [23:0] result_info;

    wire use_pcie = memory_config[8];
    wire ddr_up, pcie_up;
    wire route_up = use_pcie ? pcie_up : ddr_up;
    wire transport_owned = state == MEM_SEND || state == MEM_WAIT ||
                           state == DB_SEND || state == DB_WAIT || state == RUN;
    wire transport_lost = transport_owned && !route_up;
    wire core_rst_n = !core_reset_q;
    wire busy = state != IDLE || !core_rst_n;
    wire release_result = reg_write && reg_addr == 20 && reg_wdata == 1;

    assign role_id = ROLE_ID;
    assign role_version = ROLE_VERSION;
    assign role_status = {28'b0, result_valid, error_sticky, done_sticky, busy};

    always @(posedge clk)
        core_reset_q <= reset || transport_lost;

    wire ddr_request, ddr_idle, ddr_response;
    wire pcie_request, pcie_idle, pcie_response, pcie_error;
    wire transport_write;
    wire [63:0] transport_addr, ddr_mask;
    wire [6:0] pcie_bytes;
    wire [511:0] transport_data, ddr_data, pcie_data;
    furnace_ddr_mailbox ddr_mailbox (
        .clk(clk), .reset(reset), .request(ddr_request), .write(transport_write),
        .address({1'b0, transport_addr[30:6]}), .write_data(transport_data),
        .byte_enable(ddr_mask), .available(ddr_up), .idle(ddr_idle),
        .response(ddr_response), .read_data(ddr_data),
        .ddr_clk(ddr_clk), .ddr_reset(ddr_reset), .amm_ready(amm_ready),
        .amm_read(amm_read), .amm_write(amm_write), .amm_address(amm_address),
        .amm_readdata(amm_readdata), .amm_writedata(amm_writedata),
        .amm_burstcount(amm_burstcount), .amm_byteenable(amm_byteenable),
        .amm_readdatavalid(amm_readdatavalid)
    );
    furnace_pcie_chunk pcie_transport (
        .clk(clk), .reset(reset), .request(pcie_request), .write(transport_write),
        .address(transport_addr), .bytes(pcie_bytes), .write_data(transport_data),
        .available(pcie_up), .idle(pcie_idle), .response(pcie_response), .error(pcie_error),
        .read_data(pcie_data), .cmd_valid(dma_cmd_valid), .cmd_write(dma_cmd_write),
        .cmd_ready(dma_cmd_ready), .cmd_addr(dma_cmd_addr), .cmd_bytes(dma_cmd_bytes),
        .cpl_valid(dma_cpl_valid), .cpl_error(dma_cpl_error), .abort(dma_abort),
        .cpl_ready(dma_cpl_ready), .tx_valid(dma_tx_valid), .tx_last(dma_tx_last),
        .tx_ready(dma_tx_ready), .tx_data(dma_tx_data), .tx_keep(dma_tx_keep),
        .rx_valid(dma_rx_valid), .rx_last(dma_rx_last), .rx_ready(dma_rx_ready),
        .rx_data(dma_rx_data), .rx_keep(dma_rx_keep)
    );

    wire core_rd_valid, core_rsp_ready;
    wire [63:0] core_rd_addr;
    wire [15:0] core_rd_len;
    wire mem_ready, mem_valid, mem_last, mem_error;
    wire [511:0] mem_data;
    wire [63:0] mem_keep;
    wire from_mmio = state == MEM_SEND;
    furnace_role_memory memory (
        .clk(clk), .reset(reset), .cancel(transport_lost),
        .start_valid(from_mmio || (state == RUN && core_rd_valid)),
        .start_pcie(use_pcie), .start_write(from_mmio && mmio_write),
        .start_addr(from_mmio ? memory_addr : core_rd_addr),
        .start_len(from_mmio ? {9'b0, memory_config[6:0]} : core_rd_len),
        .start_data(staging), .pcie_base(pcie_base), .pcie_limit(pcie_limit),
        .start_ready(mem_ready), .rsp_valid(mem_valid), .rsp_last(mem_last),
        .rsp_error(mem_error), .rsp_data(mem_data), .rsp_keep(mem_keep),
        .rsp_ready(state == MEM_WAIT || (state == RUN && core_rsp_ready)),
        .ddr_request(ddr_request), .pcie_request(pcie_request), .write(transport_write),
        .address(transport_addr), .pcie_bytes(pcie_bytes), .write_data(transport_data),
        .ddr_mask(ddr_mask), .ddr_idle(ddr_idle), .ddr_response(ddr_response),
        .pcie_idle(pcie_idle), .pcie_response(pcie_response), .pcie_error(pcie_error),
        .ddr_data(ddr_data), .pcie_data(pcie_data)
    );

    wire q_cfg_ready, db_ready, ctl_valid, core_cfg_ready, core_idle;
    wire [2:0] ctl_queue, ctl_code;
    wire crc_valid, meta_valid, cpl_valid, rss_valid, rule_hit;
    wire [31:0] crc32, meta_bytes, rss_hash, action, cookie, cpl_bytes;
    wire [63:0] crc64;
    wire [511:0] header;
    wire [2:0] cpl_queue, cpl_status;
    wire [5:0] rule_index;
    wire cpl_ready = state == RUN && !result_valid && !transport_lost;
    wire ctl_ready = state == CFG_WAIT || (state == DB_WAIT && !transport_lost);
    furnace_x3_top #(.DATA_WIDTH(512)) packet_engine (
        .clk(clk), .rst_n(core_rst_n), .dma_enable(1'b1),
        .s_axis_tdata('0), .s_axis_tkeep('0), .s_axis_tvalid(1'b0), .s_axis_tlast(1'b0),
        .s_axis_tready(), .s_check_enable(2'b0), .s_expected_crc32c(32'b0),
        .s_expected_crc64_nvme(64'b0),
        .m_axis_tdata(), .m_axis_tkeep(), .m_axis_tvalid(), .m_axis_tlast(),
        .m_axis_tready(1'b1), .m_crc_valid(crc_valid), .m_crc_ready(1'b1),
        .m_crc32c(crc32), .m_crc64_nvme(crc64), .m_crc_mismatch(), .m_crc_protocol_error(),
        .cfg_valid(state == X2_CONFIG), .cfg_op(x2_config[7:6]), .cfg_index(x2_config[5:0]),
        .cfg_value(rule_value), .cfg_mask(staging), .cfg_action(x2_config[63:32]),
        .cfg_enable(x2_config[8]), .cfg_rss_key(staging[327:0]), .cfg_ready(core_cfg_ready),
        .m_meta_valid(meta_valid), .m_header(header), .m_packet_bytes(meta_bytes),
        .m_rss_hash(rss_hash), .m_rss_valid(rss_valid), .m_rule_hit(rule_hit),
        .m_rule_index(rule_index), .m_action(action), .m_meta_ready(1'b1),
        .q_cfg_valid(state == CFG_SEND), .q_cfg_id(queue_config[2:0]),
        .q_cfg_enable(queue_config[3]), .q_cfg_ring_base(ring_base),
        .q_cfg_ring_entries(queue_config[12:4]), .q_cfg_quantum(queue_config[31:16]),
        .q_cfg_rate(queue_rate), .q_cfg_burst(queue_config[47:32]), .q_cfg_ready(q_cfg_ready),
        .db_valid(state == DB_SEND && !transport_lost), .db_queue(queue_config[2:0]),
        .db_producer(producer), .db_ready(db_ready), .ctl_valid(ctl_valid),
        .ctl_queue(ctl_queue), .ctl_code(ctl_code), .ctl_ready(ctl_ready),
        .dma_rd_valid(core_rd_valid), .dma_rd_addr(core_rd_addr), .dma_rd_len(core_rd_len),
        .dma_rd_ready(state == RUN && mem_ready), .dma_rsp_valid(state == RUN && mem_valid),
        .dma_rsp_data(mem_data), .dma_rsp_keep(mem_keep), .dma_rsp_last(mem_last),
        .dma_rsp_error(mem_error), .dma_rsp_ready(core_rsp_ready),
        .dma_cpl_valid(cpl_valid), .dma_cpl_queue(cpl_queue), .dma_cpl_cookie(cookie),
        .dma_cpl_status(cpl_status), .dma_cpl_bytes(cpl_bytes), .dma_cpl_ready(cpl_ready),
        .dma_idle(core_idle)
    );

    always @(posedge clk) begin
        reg_rvalid <= !reset && reg_read;
        if (!reset && reg_read) begin
            case (reg_addr)
                 0: reg_rdata <= MAGIC;
                 1: reg_rdata <= {ROLE_VERSION, ROLE_ID};
                 2: reg_rdata <= {32'b0, role_status};
                 4: reg_rdata <= memory_addr;
                 5: reg_rdata <= {55'b0, memory_config};
                 6: reg_rdata <= pcie_base;
                 7: reg_rdata <= pcie_limit;
                 8, 9, 10, 11, 12, 13, 14, 15:
                    reg_rdata <= staging[reg_addr[2:0]*64 +: 64];
                16: reg_rdata <= ring_base;
                17: reg_rdata <= {16'b0, queue_config};
                18: reg_rdata <= {32'b0, queue_rate};
                19: reg_rdata <= {32'b0, producer};
                21: reg_rdata <= cycles;
                22: reg_rdata <= {error_code, finished_sequence};
                23: reg_rdata <= {58'b0, control_result};
                24: reg_rdata <= {32'b0, result_crc32};
                25: reg_rdata <= result_crc64;
                26: reg_rdata <= {result_hash, result_meta_bytes};
                27: reg_rdata <= {40'b0, result_info};
                28: reg_rdata <= result_completion;
                29: reg_rdata <= {result_action, 26'b0, result_rule_index};
                30: reg_rdata <= x2_config;
                31: reg_rdata <= {62'b0, pcie_up, ddr_up};
                32, 33, 34, 35, 36, 37, 38, 39:
                    reg_rdata <= result_header[reg_addr[2:0]*64 +: 64];
                40, 41, 42, 43, 44, 45, 46, 47:
                    reg_rdata <= rule_value[reg_addr[2:0]*64 +: 64];
                default: reg_rdata <= 0;
            endcase
        end else reg_rdata <= 0;
    end

    wire memory_cmd = reg_wdata == 1 || reg_wdata == 2;
    wire start_requested = reg_write && reg_addr == 3 && !busy;
    wire [31:0] reject = (memory_cmd || reg_wdata == 4) && !route_up ? ERROR_TRANSPORT_LOST :
                         memory_cmd && (memory_config[6:0] == 0 || memory_config[6:0] > 64) ?
                             ERROR_COMMAND :
                         reg_wdata == 4 && result_valid ? ERROR_RESULT_FULL :
                         reg_wdata < 1 || reg_wdata > 5 ? ERROR_COMMAND : 32'b0;
    wire command_finished = transport_lost ||
        (state == MEM_WAIT && mem_valid) ||
        (ctl_ready && ctl_valid && (state == CFG_WAIT || ctl_code != 0)) ||
        (state == RUN && core_idle) || (state == X2_CONFIG && core_cfg_ready);

    always @(posedge clk) begin
        if (reset) begin
            state <= IDLE;
            done_sticky <= 0;
            error_sticky <= 0;
            result_valid <= 0;
            mmio_write <= 0;
            memory_addr <= 0;
            memory_config <= 0;
            pcie_base <= 0;
            pcie_limit <= 0;
            staging <= 0;
            ring_base <= 0;
            queue_config <= 0;
            queue_rate <= 0;
            producer <= 0;
            cycles <= 0;
            finished_sequence <= 0;
            error_code <= 0;
            control_result <= 0;
            x2_config <= 0;
            rule_value <= 0;
            pending_crc32 <= 0;
            pending_crc64 <= 0;
            pending_meta_bytes <= 0;
            pending_hash <= 0;
            pending_header <= 0;
            pending_flags <= 0;
            pending_action <= 0;
            pending_rule_index <= 0;
            result_crc32 <= 0;
            result_crc64 <= 0;
            result_meta_bytes <= 0;
            result_hash <= 0;
            result_header <= 0;
            result_info <= 0;
            result_completion <= 0;
            result_action <= 0;
            result_rule_index <= 0;
        end else begin
            if (state != IDLE) cycles <= cycles + 1'b1;
            if (release_result) result_valid <= 0;
            if (reg_write && !release_result) begin
                if (busy) begin
                    error_sticky <= 1;
                    error_code <= ERROR_BUSY;
                end else begin
                    case (reg_addr)
                         3: if (reject != 0) begin
                                error_sticky <= 1;
                                error_code <= reject;
                            end
                         4: memory_addr <= reg_wdata;
                         5: memory_config <= reg_wdata[8:0];
                         6: pcie_base <= reg_wdata;
                         7: pcie_limit <= reg_wdata;
                         8, 9, 10, 11, 12, 13, 14, 15:
                            staging[reg_addr[2:0]*64 +: 64] <= reg_wdata;
                        16: ring_base <= reg_wdata;
                        17: queue_config <= reg_wdata[47:0];
                        18: queue_rate <= reg_wdata[31:0];
                        19: producer <= reg_wdata[31:0];
                        30: x2_config <= reg_wdata;
                        40, 41, 42, 43, 44, 45, 46, 47:
                            rule_value[reg_addr[2:0]*64 +: 64] <= reg_wdata;
                        default: begin
                            error_sticky <= 1;
                            error_code <= ERROR_COMMAND;
                        end
                    endcase
                end
            end
            if (state == RUN && !transport_lost) begin
                if (crc_valid) begin
                    pending_crc32 <= crc32;
                    pending_crc64 <= crc64;
                end
                if (meta_valid) begin
                    pending_meta_bytes <= meta_bytes;
                    pending_hash <= rss_hash;
                    pending_header <= header;
                    pending_flags <= {rule_hit, rss_valid, header[442:441]};
                    pending_action <= action;
                    pending_rule_index <= rule_index;
                end
                if (cpl_valid && cpl_ready) begin
                    result_crc32 <= cpl_status == 0 ? pending_crc32 : '0;
                    result_crc64 <= cpl_status == 0 ? pending_crc64 : '0;
                    result_meta_bytes <= cpl_status == 0 ? pending_meta_bytes : '0;
                    result_hash <= cpl_status == 0 ? pending_hash : '0;
                    result_header <= cpl_status == 0 ? pending_header : '0;
                    result_action <= cpl_status == 0 ? pending_action : '0;
                    result_rule_index <= cpl_status == 0 ? pending_rule_index : '0;
                    result_info <= {5'b0, cpl_status, 5'b0, cpl_queue, 4'b0,
                                    cpl_status == 0 ? pending_flags : 4'b0};
                    result_completion <= {cookie, cpl_bytes};
                    result_valid <= 1;
                    if (cpl_status != 0) begin
                        error_sticky <= 1;
                        error_code <= ERROR_DESCRIPTOR;
                    end
                end
            end
            if (command_finished) begin
                state <= IDLE;
                done_sticky <= 1;
                finished_sequence <= finished_sequence + 1'b1;
            end
            if (transport_lost) begin
                error_sticky <= 1;
                error_code <= ERROR_TRANSPORT_LOST;
            end else case (state)
                IDLE: if (start_requested && reject == 0) begin
                    done_sticky <= 0;
                    error_sticky <= 0;
                    error_code <= 0;
                    cycles <= 0;
                    case (reg_wdata)
                        1, 2: begin
                            mmio_write <= reg_wdata == 2;
                            state <= MEM_SEND;
                        end
                        3: state <= CFG_SEND;
                        4: state <= DB_SEND;
                        5: state <= X2_CONFIG;
                        default: state <= IDLE;
                    endcase
                end
                MEM_SEND: if (mem_ready) state <= MEM_WAIT;
                MEM_WAIT: if (mem_valid) begin
                    if (mem_error) begin
                        error_sticky <= 1;
                        error_code <= ERROR_MEMORY;
                    end else if (!mmio_write) staging <= mem_data;
                end
                CFG_SEND: if (q_cfg_ready) state <= CFG_WAIT;
                DB_SEND: if (db_ready) state <= DB_WAIT;
                CFG_WAIT, DB_WAIT: if (ctl_valid && ctl_ready) begin
                    control_result <= {ctl_queue, ctl_code};
                    if (ctl_code != 0) begin
                        error_sticky <= 1;
                        error_code <= ERROR_QUEUE_CONTROL;
                    end else if (state == DB_WAIT) state <= RUN;
                end
                RUN, X2_CONFIG: ;
                default: state <= IDLE;
            endcase
        end
    end
endmodule

`default_nettype wire
