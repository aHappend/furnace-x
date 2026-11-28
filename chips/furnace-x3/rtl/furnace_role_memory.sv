`default_nettype none

module furnace_role_memory (
    input wire clk, reset, cancel,
    input wire start_valid, start_pcie, start_write,
    input wire [63:0] start_addr, pcie_base, pcie_limit,
    input wire [15:0] start_len,
    input wire [511:0] start_data,
    output wire start_ready,
    output wire rsp_valid, rsp_last, rsp_error,
    output wire [511:0] rsp_data,
    output wire [63:0] rsp_keep,
    input wire rsp_ready,

    output wire ddr_request, pcie_request, write,
    output wire [63:0] address,
    output wire [6:0] pcie_bytes,
    output wire [511:0] write_data,
    output wire [63:0] ddr_mask,
    input wire ddr_idle, ddr_response, pcie_idle, pcie_response, pcie_error,
    input wire [511:0] ddr_data, pcie_data
);
    localparam [64:0] DDR_LIMIT = 65'h0000_0000_8000_0000;
    typedef enum logic [3:0] {
        IDLE, RANGE_CHECK, PLAN, WR_SELECT, WR_ALIGN, WR_PACK,
        ISSUE, WAIT_CHUNK, RD_TRIM, RD_ALIGN, MERGE, RESULT, FAILED
    } state_t;
    state_t state;
    reg use_pcie, writing;
    reg [63:0] ptr, native_address;
    reg [64:0] end_address;
    reg [15:0] remaining;
    reg [6:0] filled, count, native_bytes;
    reg [5:0] offset;
    reg [511:0] staging, shifted, window, assembly;
    reg cache_valid;
    reg [58:0] cached_address;
    reg [6:0] cached_bytes;
    reg [511:0] cached_data;
    reg last_q;

    wire [5:0] prefix = use_pcie ? {1'b0, ptr[4:0]} : ptr[5:0];
    wire [6:0] capacity = (use_pcie && (&ptr[11:5])) ? 7'd32 : 7'd64;
    wire [6:0] native_room = capacity - {1'b0, prefix};
    wire [6:0] result_room = 7'd64 - filled;
    wire [6:0] native_take = remaining < {9'b0, native_room} ? remaining[6:0] : native_room;
    wire [6:0] take = native_take < result_room ? native_take : result_room;
    // On reads, fetch through the native boundary or logical end, whichever
    // comes first. The next core beat can reuse bytes beyond this beat's tail.
    wire [6:0] native_rounded = ({1'b0, prefix} + (writing ? take : native_take) + 7'd3) & 7'h7c;
    wire [6:0] next_filled = filled + count;
    wire final_chunk = remaining == {9'b0, count};
    wire pcie_range_ok = pcie_base[4:0] == 0 && pcie_limit[4:0] == 0 &&
                         ptr >= pcie_base && end_address <= {1'b0, pcie_limit} &&
                         (!writing || ptr[4:0] == 0);
    wire ddr_range_ok = end_address <= DDR_LIMIT;
    wire issue = state == ISSUE && !reset && !cancel;
    wire cache_hit = !writing && cache_valid && cached_address == native_address[63:5] &&
                     (!use_pcie || cached_bytes >= native_bytes);
    wire [511:0] chunk_data = use_pcie ? pcie_data : ddr_data;

    function automatic [63:0] low_keep(input [6:0] nbytes);
        low_keep = 64'hffff_ffff_ffff_ffff >> (7'd64 - nbytes);
    endfunction

    function automatic [511:0] trim(input [511:0] data, input [6:0] nbytes);
        for (int i = 0; i < 64; i = i + 1)
            trim[i*8 +: 8] = 7'(i) < nbytes ? data[i*8 +: 8] : 8'b0;
    endfunction

    assign start_ready = !reset && !cancel && state == IDLE;
    assign rsp_valid = !reset && !cancel && (state == RESULT || state == FAILED);
    assign rsp_last = last_q || state == FAILED;
    assign rsp_error = state == FAILED;
    assign rsp_data = rsp_error || writing ? '0 : assembly;
    assign rsp_keep = rsp_error || writing ? '0 : low_keep(filled);
    assign ddr_request = issue && !cache_hit && !use_pcie;
    assign pcie_request = issue && !cache_hit && use_pcie;
    assign write = writing;
    assign address = native_address;
    assign pcie_bytes = native_bytes;
    assign write_data = window;
    assign ddr_mask = writing ? low_keep(count) << offset : {64{1'b1}};

    always @(posedge clk) begin
        if (reset || cancel) begin
            state <= IDLE;
            use_pcie <= 0;
            writing <= 0;
            ptr <= 0;
            native_address <= 0;
            end_address <= 0;
            remaining <= 0;
            filled <= 0;
            count <= 0;
            native_bytes <= 0;
            offset <= 0;
            staging <= 0;
            shifted <= 0;
            window <= 0;
            assembly <= 0;
            cache_valid <= 0;
            last_q <= 0;
        end else begin
            case (state)
                IDLE: if (start_valid && start_ready) begin
                    use_pcie <= start_pcie;
                    writing <= start_write;
                    ptr <= start_addr;
                    end_address <= {1'b0, start_addr} + {49'b0, start_len};
                    remaining <= start_len;
                    staging <= start_data;
                    filled <= 0;
                    assembly <= 0;
                    cache_valid <= 0;
                    last_q <= 0;
                    state <= RANGE_CHECK;
                end
                RANGE_CHECK: begin
                    if (remaining == 0 || (writing && remaining > 64) ||
                        (use_pcie ? !pcie_range_ok : !ddr_range_ok))
                        state <= FAILED;
                    else
                        state <= PLAN;
                end
                PLAN: begin
                    count <= take;
                    offset <= prefix;
                    native_address <= use_pcie ? {ptr[63:5], 5'b0} : {ptr[63:6], 6'b0};
                    native_bytes <= native_rounded;
                    if (writing) begin
                        shifted <= staging >> {filled[5:3], 6'b0};
                        state <= WR_SELECT;
                    end else state <= ISSUE;
                end
                WR_SELECT: begin
                    window <= shifted >> {filled[2:0], 3'b0};
                    state <= WR_ALIGN;
                end
                WR_ALIGN: begin
                    shifted <= trim(window, count) << {offset[5:3], 6'b0};
                    state <= WR_PACK;
                end
                WR_PACK: begin
                    window <= shifted << {offset[2:0], 3'b0};
                    state <= ISSUE;
                end
                ISSUE: begin
                    if (cache_hit) begin
                        shifted <= cached_data >> {offset[5:3], 6'b0};
                        state <= RD_TRIM;
                    end else if (use_pcie ? pcie_idle : ddr_idle)
                        state <= WAIT_CHUNK;
                end
                WAIT_CHUNK: if (use_pcie ? pcie_response : ddr_response) begin
                    if (use_pcie && pcie_error) state <= FAILED;
                    else if (writing) state <= MERGE;
                    else begin
                        cached_data <= chunk_data;
                        cached_address <= native_address[63:5];
                        cached_bytes <= native_bytes;
                        cache_valid <= 1;
                        shifted <= chunk_data >> {offset[5:3], 6'b0};
                        state <= RD_TRIM;
                    end
                end
                RD_TRIM: begin
                    window <= shifted >> {offset[2:0], 3'b0};
                    state <= RD_ALIGN;
                end
                RD_ALIGN: begin
                    shifted <= trim(window, count) << {filled[5:3], 6'b0};
                    state <= MERGE;
                end
                MERGE: begin
                    if (!writing) assembly <= assembly | (shifted << {filled[2:0], 3'b0});
                    filled <= next_filled;
                    ptr <= ptr + {57'b0, count};
                    remaining <= remaining - {9'b0, count};
                    last_q <= final_chunk;
                    if (final_chunk || next_filled == 64) state <= RESULT;
                    else state <= PLAN;
                end
                RESULT: if (rsp_ready) begin
                    if (last_q) state <= IDLE;
                    else begin
                        filled <= 0;
                        assembly <= 0;
                        state <= PLAN;
                    end
                end
                FAILED: if (rsp_ready) state <= IDLE;
                default: state <= IDLE;
            endcase
        end
    end
endmodule

`default_nettype wire
