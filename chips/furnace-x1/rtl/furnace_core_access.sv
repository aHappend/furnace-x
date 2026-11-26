`default_nettype none

// Exclusive, host-driven access to the actual core's public stream ports.
// One pending input and independent one-entry payload/result captures bound
// storage; this facility never substitutes for the normal DMA/DDR job path.
module furnace_core_access #(
    parameter integer DATA_WIDTH = 512
) (
    input wire clk, rst_n,
    input wire start_allowed,
    input wire write,
    input wire [17:0] address,
    input wire [63:0] writedata,
    output reg [63:0] readdata,
    output reg active,
    output wire input_valid,
    input wire input_ready,
    output wire [DATA_WIDTH-1:0] input_data,
    output wire [(DATA_WIDTH/8)-1:0] input_keep,
    output wire input_last,
    output wire [1:0] check_enable,
    output wire [31:0] expected32,
    output wire [63:0] expected64,
    input wire output_valid,
    output wire output_ready,
    input wire [DATA_WIDTH-1:0] output_data,
    input wire [(DATA_WIDTH/8)-1:0] output_keep,
    input wire output_last,
    input wire crc_valid,
    output wire crc_ready,
    input wire [31:0] crc32,
    input wire [63:0] crc64,
    input wire [1:0] mismatch,
    input wire protocol_error
);
    reg [511:0] staging_data, pending_data, captured_data;
    reg [63:0] staging_keep, pending_keep, captured_keep;
    reg [2:0] staging_meta, pending_meta;
    reg [31:0] staging32, pending32, captured32;
    reg [63:0] staging64, pending64, captured64;
    reg pending, payload_valid, result_valid, rejected, captured_last;
    reg [2:0] captured_flags;
    reg [1:0] sink_enable;
    reg [63:0] cycles, inputs, outputs, results;
    reg [63:0] first_input, first_output_visible, first_result_visible;
    reg [63:0] last_input, last_output, last_result;
    reg input_seen, output_seen, result_seen;
    wire [15:0] word = address[15:0];
    wire mapped_page = address[17:16] == 0;
    wire [2:0] staging_word = word[2:0] - 3'd2;
    wire [511:0] live_data = {{(512-DATA_WIDTH){1'b0}}, output_data};
    wire control = write && mapped_page && word == 16'h0100;
    wire start = control && writedata[0];
    wire stop = control && !writedata[0] && writedata[1];
    wire enqueue = control && !writedata[0] && !writedata[1] && writedata[2];
    wire accept_input = input_valid && input_ready;
    wire accept_output = output_valid && output_ready;
    wire accept_result = crc_valid && crc_ready;

    assign input_valid = rst_n && active && pending;
    assign input_data = pending_data[DATA_WIDTH-1:0];
    assign input_keep = pending_keep[(DATA_WIDTH/8)-1:0];
    assign input_last = pending_meta[0];
    assign check_enable = pending_meta[2:1];
    assign expected32 = pending32;
    assign expected64 = pending64;
    assign output_ready = rst_n && active && sink_enable[0] && !payload_valid;
    assign crc_ready = rst_n && active && sink_enable[1] && !result_valid;

    always @* begin
        readdata = 0;
        if (mapped_page) case (word)
            16'h0101: readdata = {62'b0, sink_enable};
            16'h010a: readdata = staging_keep;
            16'h010b: readdata = {61'b0, staging_meta};
            16'h010c: readdata = {32'b0, staging32};
            16'h010d: readdata = staging64;
            16'h0118: readdata = captured_keep;
            16'h0119: readdata = {63'b0, captured_last};
            16'h011a: readdata = {32'b0, captured32};
            16'h011b: readdata = captured64;
            16'h011c: readdata = {61'b0, captured_flags};
            16'h011d: readdata = {51'b0, result_seen, output_seen, input_seen,
                crc_ready, output_ready, crc_valid, output_valid, input_ready,
                rejected, result_valid, payload_valid, pending, active};
            16'h011e: readdata = cycles;
            16'h011f: readdata = inputs;
            16'h0120: readdata = outputs;
            16'h0121: readdata = results;
            16'h0122: readdata = first_input;
            16'h0123: readdata = first_output_visible;
            16'h0124: readdata = first_result_visible;
            16'h0125: readdata = last_input;
            16'h0126: readdata = last_output;
            16'h0127: readdata = last_result;
            16'h0138: readdata = {{(64-DATA_WIDTH/8){1'b0}}, output_keep};
            16'h0139: readdata = {63'b0, output_last};
            16'h013a: readdata = {32'b0, crc32};
            16'h013b: readdata = crc64;
            16'h013c: readdata = {61'b0, protocol_error, mismatch};
            16'h013d: readdata = 64'(DATA_WIDTH);
            default: begin
                if (word >= 16'h0102 && word <= 16'h0109)
                    readdata = staging_data[{staging_word, 6'b0} +: 64];
                else if (word >= 16'h0110 && word <= 16'h0117)
                    readdata = captured_data[{word[2:0], 6'b0} +: 64];
                else if (word >= 16'h0130 && word <= 16'h0137)
                    readdata = live_data[{word[2:0], 6'b0} +: 64];
            end
        endcase
    end

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            active <= 0;
            staging_data <= 0;
            staging_keep <= 0;
            staging_meta <= 0;
            staging32 <= 0;
            staging64 <= 0;
            pending_data <= 0;
            pending_keep <= 0;
            pending_meta <= 0;
            pending32 <= 0;
            pending64 <= 0;
            pending <= 0;
            payload_valid <= 0;
            result_valid <= 0;
            rejected <= 0;
            captured_data <= 0;
            captured_keep <= 0;
            captured_last <= 0;
            captured32 <= 0;
            captured64 <= 0;
            captured_flags <= 0;
            sink_enable <= 0;
            cycles <= 0;
            inputs <= 0;
            outputs <= 0;
            results <= 0;
            first_input <= 0;
            first_output_visible <= 0;
            first_result_visible <= 0;
            last_input <= 0;
            last_output <= 0;
            last_result <= 0;
            input_seen <= 0;
            output_seen <= 0;
            result_seen <= 0;
        end else begin
            if (active) begin
                cycles <= cycles + 1'b1;
                if (accept_input) begin
                    pending <= 0;
                    inputs <= inputs + 1'b1;
                    last_input <= cycles;
                    if (!input_seen) begin
                        first_input <= cycles;
                        input_seen <= 1'b1;
                    end
                end
                if (output_valid && !output_seen) begin
                    first_output_visible <= cycles;
                    output_seen <= 1'b1;
                end
                if (crc_valid && !result_seen) begin
                    first_result_visible <= cycles;
                    result_seen <= 1'b1;
                end
                if (accept_output) begin
                    captured_data <= {{(512-DATA_WIDTH){1'b0}}, output_data};
                    captured_keep <= {{(64-DATA_WIDTH/8){1'b0}}, output_keep};
                    captured_last <= output_last;
                    payload_valid <= 1'b1;
                    outputs <= outputs + 1'b1;
                    last_output <= cycles;
                end
                if (accept_result) begin
                    captured32 <= crc32;
                    captured64 <= crc64;
                    captured_flags <= {protocol_error, mismatch};
                    result_valid <= 1'b1;
                    results <= results + 1'b1;
                    last_result <= cycles;
                end
            end
            if (write && mapped_page) begin
                case (word)
                    16'h0101: sink_enable <= writedata[1:0];
                    16'h010a: staging_keep <= writedata;
                    16'h010b: staging_meta <= writedata[2:0];
                    16'h010c: staging32 <= writedata[31:0];
                    16'h010d: staging64 <= writedata;
                    default: if (word >= 16'h0102 && word <= 16'h0109)
                        staging_data[{staging_word, 6'b0} +: 64] <= writedata;
                endcase
            end
            if (start) begin
                if (!active && start_allowed) begin
                    active <= 1'b1;
                    pending <= 0;
                    payload_valid <= 0;
                    result_valid <= 0;
                    rejected <= 0;
                    captured_data <= 0;
                    captured_keep <= 0;
                    captured_last <= 0;
                    captured32 <= 0;
                    captured64 <= 0;
                    captured_flags <= 0;
                    cycles <= 0;
                    inputs <= 0;
                    outputs <= 0;
                    results <= 0;
                    first_input <= 0;
                    first_output_visible <= 0;
                    first_result_visible <= 0;
                    last_input <= 0;
                    last_output <= 0;
                    last_result <= 0;
                    input_seen <= 0;
                    output_seen <= 0;
                    result_seen <= 0;
                end else
                    rejected <= 1'b1;
            end else if (stop) begin
                active <= 0;
                pending <= 0;
            end else if (control) begin
                if (enqueue) begin
                    if (active && !pending) begin
                        pending_data <= staging_data;
                        pending_keep <= staging_keep;
                        pending_meta <= staging_meta;
                        pending32 <= staging32;
                        pending64 <= staging64;
                        pending <= 1'b1;
                    end else
                        rejected <= 1'b1;
                end
                // A concurrent transfer wins over clearing its capture.
                if (writedata[3] && !accept_output)
                    payload_valid <= 0;
                if (writedata[4] && !accept_result)
                    result_valid <= 0;
            end
        end
    end
endmodule

`default_nettype wire
