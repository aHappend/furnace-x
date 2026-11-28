`default_nettype none

module furnace_ddr_mailbox (
    input wire clk, reset,
    input wire request, write,
    input wire [25:0] address,
    input wire [511:0] write_data,
    input wire [63:0] byte_enable,
    output wire available, idle,
    output wire response,
    output reg [511:0] read_data,

    input wire ddr_clk, ddr_reset,
    input wire amm_ready,
    output wire amm_read, amm_write,
    output reg [25:0] amm_address,
    output reg [511:0] amm_writedata,
    output wire [6:0] amm_burstcount,
    output wire [63:0] amm_byteenable,
    input wire [511:0] amm_readdata,
    input wire amm_readdatavalid
);
    (* altera_attribute = "-name SYNCHRONIZER_IDENTIFICATION \"FORCED IF ASYNCHRONOUS\"" *)
    reg [2:0] ddr_release = '1;
    always @(posedge ddr_clk or posedge ddr_reset)
        if (ddr_reset) ddr_release <= '1;
        else ddr_release <= {ddr_release[1:0], 1'b0};
    wire ddr_hold = ddr_release[2];

    localparam COMMAND_WIDTH = 1 + 26 + 512 + 64;
    (* ramstyle = "M20K, no_rw_check" *) reg [COMMAND_WIDTH-1:0] command_ram [0:1];
    (* ramstyle = "M20K, no_rw_check" *) reg [511:0] response_ram [0:1];
    reg [COMMAND_WIDTH-1:0] command_read_q;
    reg [511:0] response_read_q;
    reg command_slot /* synthesis preserve dont_replicate */ = 0;
    reg return_slot;
    reg request_q, acknowledge_q /* synthesis preserve dont_replicate */;
    reg source_reset_q, destination_reset_q, source_reset_ack_q, destination_reset_ack_q
        /* synthesis preserve dont_replicate */;
    reg destination_idle_q, destination_available_q /* synthesis preserve dont_replicate */;
    (* altera_attribute = "-name SYNCHRONIZER_IDENTIFICATION \"FORCED IF ASYNCHRONOUS\"" *)
    reg [1:0] request_sync, acknowledge_sync, idle_sync, available_sync, command_slot_sync
        /* synthesis preserve dont_replicate */;
    (* altera_attribute = "-name SYNCHRONIZER_IDENTIFICATION \"FORCED IF ASYNCHRONOUS\"" *)
    reg [1:0] source_reset_sync, source_reset_ack_sync, destination_reset_sync, destination_reset_ack_sync
        /* synthesis preserve dont_replicate */;
    typedef enum logic [2:0] {S_IDLE, S_ISSUE, S_WAIT, S_RESULT, S_DRAIN} source_state_t;
    typedef enum logic [2:0] {D_DROP, D_IDLE, D_FETCH, D_CAPTURE, D_COMMAND, D_READ_WAIT, D_ACK} ddr_state_t;
    source_state_t source_state;
    ddr_state_t ddr_state;
    reg write_q;
    reg [63:0] mask_q;
    wire destination_available = !ddr_hold && !destination_reset_q &&
                                 !destination_reset_ack_q && !source_reset_sync[1] &&
                                 !source_reset_ack_sync[1];
    wire command_push = request && idle;
    wire command_pending = destination_available && request_sync[1];
    wire read_complete = (ddr_state == D_READ_WAIT || (amm_read && amm_ready)) &&
                         amm_readdatavalid;
    wire command_active = !ddr_hold && ddr_state == D_COMMAND;

    assign available = !reset && !source_reset_q && !source_reset_ack_q &&
                       !destination_reset_sync[1] && !destination_reset_ack_sync[1] &&
                       available_sync[1];
    assign idle = available && source_state == S_IDLE && idle_sync[1] && !acknowledge_sync[1];
    assign response = available && source_state == S_RESULT;
    assign amm_read = command_active && !write_q;
    assign amm_write = command_active && write_q;
    assign amm_burstcount = command_active ? 7'd1 : 7'd0;
    assign amm_byteenable = command_active ? mask_q : 64'b0;

    // Both reset notices are held until acknowledged. A reset on the role
    // side leaves the DDR worker alive to finish any already presented command.
    always @(posedge clk) begin
        if (reset) begin
            acknowledge_sync <= 0;
            idle_sync <= 0;
            available_sync <= 0;
            destination_reset_sync <= 0;
            destination_reset_ack_sync <= 0;
            source_reset_q <= 1;
            source_reset_ack_q <= 0;
        end else begin
            acknowledge_sync <= {acknowledge_sync[0], acknowledge_q};
            idle_sync <= {idle_sync[0], destination_idle_q};
            available_sync <= {available_sync[0], destination_available_q};
            destination_reset_sync <= {destination_reset_sync[0], destination_reset_q};
            destination_reset_ack_sync <= {destination_reset_ack_sync[0], destination_reset_ack_q};
            source_reset_ack_q <= destination_reset_sync[1];
            if (destination_reset_ack_sync[1])
                source_reset_q <= 0;
        end
    end

    always @(posedge ddr_clk or posedge ddr_hold) begin
        if (ddr_hold) begin
            request_sync <= 0;
            command_slot_sync <= 0;
            source_reset_sync <= 0;
            source_reset_ack_sync <= 0;
            destination_reset_q <= 1;
            destination_reset_ack_q <= 0;
            destination_available_q <= 0;
            destination_idle_q <= 0;
        end else begin
            request_sync <= {request_sync[0], request_q};
            command_slot_sync <= {command_slot_sync[0], command_slot};
            source_reset_sync <= {source_reset_sync[0], source_reset_q};
            source_reset_ack_sync <= {source_reset_ack_sync[0], source_reset_ack_q};
            destination_reset_ack_q <= source_reset_sync[1];
            if (source_reset_ack_sync[1])
                destination_reset_q <= 0;
            destination_available_q <= destination_available;
            destination_idle_q <= destination_available && ddr_state == D_IDLE &&
                                  !request_sync[1] && !acknowledge_q;
        end
    end

    // Keep each dual-clock RAM in simple-dual-port form with an unconditional,
    // unreset read register. Only the read samples qualified by ownership are used.
    always @(posedge clk)
        if (command_push)
            command_ram[~command_slot] <= {write, address, write_data, byte_enable};
    always @(posedge ddr_clk)
        command_read_q <= command_ram[command_slot_sync[1]];

    always @(posedge ddr_clk)
        if (!ddr_hold && read_complete)
            response_ram[return_slot] <= amm_readdata;
    always @(posedge clk)
        response_read_q <= response_ram[command_slot];

    // Publish the slot before the request. It cannot be reused until both
    // owners have drained. A response read overlapping the write is ignored:
    // the synchronized acknowledgement arrives after the read port has refreshed.
    always @(posedge clk) begin
        if (command_push)
            command_slot <= ~command_slot;
        if (source_state == S_WAIT && available && acknowledge_sync[1])
            read_data <= response_read_q;
    end
    always @(posedge ddr_clk) begin
        if (ddr_state == D_FETCH && command_pending)
            return_slot <= command_slot_sync[1];
        if (ddr_state == D_CAPTURE && command_pending)
            {write_q, amm_address, amm_writedata, mask_q} <= command_read_q;
    end

    always @(posedge clk) begin
        if (reset) begin
            source_state <= S_IDLE;
            request_q <= 0;
        end else begin
            case (source_state)
                S_IDLE: if (command_push) source_state <= S_ISSUE;
                S_ISSUE: if (available) begin
                    request_q <= 1;
                    source_state <= S_WAIT;
                end else source_state <= S_DRAIN;
                S_WAIT: if (!available) begin
                    request_q <= 0;
                    source_state <= S_DRAIN;
                end else if (acknowledge_sync[1])
                    source_state <= S_RESULT;
                S_RESULT: begin
                    request_q <= 0;
                    source_state <= S_DRAIN;
                end
                S_DRAIN: if (available && idle_sync[1] && !acknowledge_sync[1])
                    source_state <= S_IDLE;
                default: source_state <= S_IDLE;
            endcase
        end
    end

    always @(posedge ddr_clk or posedge ddr_hold) begin
        if (ddr_hold) begin
            ddr_state <= D_DROP;
            acknowledge_q <= 0;
        end else begin
            case (ddr_state)
                D_DROP: if (destination_available && !request_sync[1])
                    ddr_state <= D_IDLE;
                D_IDLE: if (!destination_available)
                    ddr_state <= D_DROP;
                else if (request_sync[1])
                    ddr_state <= D_FETCH;
                // Allow the synchronized slot selector to settle before the RAM read.
                D_FETCH: if (command_pending)
                    ddr_state <= D_CAPTURE;
                else
                    ddr_state <= D_DROP;
                D_CAPTURE: if (command_pending)
                    ddr_state <= D_COMMAND;
                else
                    ddr_state <= D_DROP;
                D_COMMAND: if (amm_ready) begin
                    if (!write_q && !amm_readdatavalid)
                        ddr_state <= D_READ_WAIT;
                    else if (destination_available && request_sync[1]) begin
                        acknowledge_q <= 1;
                        ddr_state <= D_ACK;
                    end else
                        ddr_state <= D_DROP;
                end
                D_READ_WAIT: if (amm_readdatavalid) begin
                    if (destination_available && request_sync[1]) begin
                        acknowledge_q <= 1;
                        ddr_state <= D_ACK;
                    end else
                        ddr_state <= D_DROP;
                end
                D_ACK: if (!destination_available || !request_sync[1]) begin
                    acknowledge_q <= 0;
                    ddr_state <= D_DROP;
                end
                default: ddr_state <= D_DROP;
            endcase
        end
    end
endmodule

`default_nettype wire
