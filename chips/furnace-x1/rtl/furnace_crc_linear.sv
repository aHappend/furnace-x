`default_nettype none

module furnace_crc_linear #(
    parameter integer WIDTH = 32,
    parameter integer INPUT_WIDTH = WIDTH,
    parameter [WIDTH-1:0] POLYNOMIAL = 32'h82f63b78,
    parameter integer BIT_STEPS = 8,
    parameter integer INVERSE = 0
) (
    input  wire [INPUT_WIDTH-1:0] value_in,
    output wire [WIDTH-1:0] value_out
);
    localparam integer LEAVES = (INPUT_WIDTH <= 8) ? 8 :
                               (INPUT_WIDTH <= 32) ? 32 : 64;

    function automatic [WIDTH-1:0] column;
        input integer position;
        reg [WIDTH-1:0] state;
        integer step;
        begin
            state = {{(WIDTH-1){1'b0}}, 1'b1} << position;
            for (step = 0; step < BIT_STEPS; step = step + 1) begin
                if (INVERSE != 0) begin
                    if (state[WIDTH-1])
                        state = ((state ^ POLYNOMIAL) << 1) |
                                {{(WIDTH-1){1'b0}}, 1'b1};
                    else
                        state = state << 1;
                end else begin
                    if (state[0])
                        state = (state >> 1) ^ POLYNOMIAL;
                    else
                        state = state >> 1;
                end
            end
            column = state;
        end
    endfunction

    function automatic [WIDTH-1:0] reduce_tree(input [WIDTH*LEAVES-1:0] terms);
        reg [WIDTH-1:0] tree [0:2*LEAVES-2];
        integer node;
        begin
            for (node = 0; node < LEAVES; node = node + 1)
                tree[LEAVES-1+node] = terms[WIDTH*node +: WIDTH];
            for (node = LEAVES-2; node >= 0; node = node - 1)
                tree[node] = tree[2*node+1] ^ tree[2*node+2];
            reduce_tree = tree[0];
        end
    endfunction

    wire [WIDTH*LEAVES-1:0] terms;
    genvar leaf;
    generate
        for (leaf = 0; leaf < LEAVES; leaf = leaf + 1) begin : g_leaf
            if (leaf < INPUT_WIDTH) begin : g_used
                localparam [WIDTH-1:0] COEFFICIENT = column(leaf);
                assign terms[WIDTH*leaf +: WIDTH] =
                    COEFFICIENT & {WIDTH{value_in[leaf]}};
            end else begin : g_unused
                assign terms[WIDTH*leaf +: WIDTH] = {WIDTH{1'b0}};
            end
        end
    endgenerate
    assign value_out = reduce_tree(terms);
endmodule

`default_nettype wire
