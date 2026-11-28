`default_nettype none

module furnace_pcie_chunk (
    input wire clk, reset,
    input wire request, write,
    input wire [63:0] address,
    input wire [6:0] bytes,
    input wire [511:0] write_data,
    output wire available, idle, response, error,
    output wire [511:0] read_data,

    output wire cmd_valid, cmd_write,
    input wire cmd_ready,
    output reg [63:0] cmd_addr,
    output wire [25:0] cmd_bytes,
    input wire cpl_valid, cpl_error, abort,
    output wire cpl_ready,
    output wire tx_valid, tx_last,
    input wire tx_ready,
    output wire [127:0] tx_data,
    output wire [15:0] tx_keep,
    input wire rx_valid, rx_last,
    output wire rx_ready,
    input wire [127:0] rx_data,
    input wire [15:0] rx_keep
);
    typedef enum logic [2:0] {RECOVER, IDLE, ISSUE, STREAM, RESULT} state_t;
    state_t state;
    reg writing, frame_done, completion_done, failed;
    reg [6:0] length, left;
    reg [1:0] word_index;
    reg [511:0] payload;
    wire [4:0] lanes = left > 16 ? 5'd16 : left[4:0];
    wire [15:0] keep = 16'hffff >> (5'd16 - lanes);
    wire terminal = left <= 16;
    wire tx_take = tx_valid && tx_ready;
    wire rx_take = rx_valid && rx_ready;
    wire frame_end = (rx_take && rx_last) || (tx_take && tx_last);
    wire rx_bad = rx_take && (rx_keep != keep || rx_last != terminal || left == 0);

    assign available = !reset && !abort && state != RECOVER;
    assign idle = available && state == IDLE && cmd_ready;
    assign response = available && state == RESULT;
    assign error = failed;
    assign read_data = payload;
    assign cmd_valid = available && state == ISSUE;
    assign cmd_write = (state == ISSUE || state == STREAM) && writing;
    assign cmd_bytes = {19'b0, length};
    assign cpl_ready = 1'b1;
    assign tx_valid = available && state == STREAM && writing && !frame_done;
    assign tx_last = terminal;
    assign tx_data = payload[word_index*128 +: 128];
    assign tx_keep = keep;
    assign rx_ready = available && state == STREAM && !writing && !frame_done;

    always @(posedge clk) begin
        if (reset || abort) begin
            state <= RECOVER;
            writing <= 0;
            cmd_addr <= 0;
            length <= 0;
            left <= 0;
            word_index <= 0;
            frame_done <= 0;
            completion_done <= 0;
            failed <= 0;
            payload <= 0;
        end else begin
            case (state)
                // Read-side readiness proves that the shell released both its
                // command credit and RX frame ownership after abort/reset.
                RECOVER: if (cmd_ready) state <= IDLE;
                IDLE: if (request && idle) begin
                    cmd_addr <= address;
                    writing <= write;
                    length <= bytes;
                    left <= bytes;
                    word_index <= 0;
                    frame_done <= 0;
                    completion_done <= 0;
                    failed <= 0;
                    payload <= write ? write_data : '0;
                    state <= ISSUE;
                end
                ISSUE: if (cmd_ready) state <= STREAM;
                STREAM: begin
                    if (tx_take || rx_take) begin
                        left <= left - {2'b0, lanes};
                        if (!terminal) word_index <= word_index + 1'b1;
                    end
                    if (rx_take && left != 0)
                        payload[word_index*128 +: 128] <= rx_data;
                    if (frame_end) frame_done <= 1;
                    if (cpl_valid) completion_done <= 1;
                    if (rx_bad || (cpl_valid && (cpl_error || completion_done))) failed <= 1;
                    if ((cpl_valid && cpl_error) ||
                        ((cpl_valid || completion_done) && (frame_end || frame_done)))
                        state <= RESULT;
                end
                RESULT: state <= IDLE;
                default: state <= RECOVER;
            endcase
        end
    end
endmodule

`default_nettype wire
