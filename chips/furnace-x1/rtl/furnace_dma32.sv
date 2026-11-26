`default_nettype none

module furnace_dma32 (
    input wire clk, reset,
    input wire request, write,
    input wire [63:0] address,
    input wire [255:0] write_data,
    output wire available, idle,
    output wire response,
    output wire transfer_error,
    output reg [255:0] read_data,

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
    typedef enum logic [1:0] {IDLE, COMMAND, TRANSFER, RESPONSE} state_t;
    state_t state;
    reg write_q, data_done, completion_done;
    reg [1:0] beat;
    reg error_q, awaiting_reset;
    reg [255:0] tx_word;
    wire tx_take = tx_valid && tx_ready;
    wire rx_take = rx_valid && rx_ready;
    wire data_end = (tx_take && tx_last) || (rx_take && rx_last);

    assign available = !reset && !abort && !awaiting_reset;
    assign idle = available && state == IDLE;
    assign response = state == RESPONSE;
    assign transfer_error = error_q;
    assign cmd_valid = available && state == COMMAND;
    assign cmd_write = write_q;
    assign cmd_bytes = 26'd32;
    assign cpl_ready = 1'b1;
    assign tx_valid = available && state == TRANSFER && write_q && !data_done;
    assign tx_last = beat == 2'd1;
    assign tx_data = tx_last ? tx_word[255:128] : tx_word[127:0];
    assign tx_keep = 16'hffff;
    assign rx_ready = available && state == TRANSFER && !write_q && !data_done;

    always @(posedge clk) begin
        if (reset || abort) begin
            state <= IDLE;
            write_q <= 0;
            cmd_addr <= 0;
            tx_word <= 0;
            read_data <= 0;
            beat <= 0;
            data_done <= 0;
            completion_done <= 0;
            error_q <= 0;
            awaiting_reset <= 0;
        end else begin
            case (state)
                IDLE: if (request && idle) begin
                    write_q <= write;
                    cmd_addr <= address;
                    tx_word <= write_data;
                    beat <= 0;
                    data_done <= 0;
                    completion_done <= 0;
                    error_q <= 0;
                    state <= COMMAND;
                end
                COMMAND: if (cmd_ready)
                    state <= TRANSFER;
                TRANSFER: begin
                    if (tx_take || rx_take) begin
                        if (beat != 2'd2)
                            beat <= beat + 1'b1;
                        if (data_end)
                            data_done <= 1'b1;
                    end
                    if (rx_take) begin
                        if (beat == 0)
                            read_data[127:0] <= rx_data;
                        if (beat == 1)
                            read_data[255:128] <= rx_data;
                        if (rx_keep != 16'hffff || rx_last != (beat == 1))
                            error_q <= 1'b1;
                    end
                    if (cpl_valid)
                        completion_done <= 1'b1;
                    if (cpl_valid && (cpl_error || completion_done)) begin
                        error_q <= 1'b1;
                        // A failed native command need not have an RX frame boundary.
                        // The shell's sticky native fault must reset before reuse.
                        awaiting_reset <= 1'b1;
                        state <= RESPONSE;
                    end else if ((completion_done || cpl_valid) && (data_done || data_end)) begin
                        state <= RESPONSE;
                    end
                end
                RESPONSE: begin
                    error_q <= 0;
                    state <= IDLE;
                end
                default: state <= IDLE;
            endcase
        end
    end
endmodule

`default_nettype wire
