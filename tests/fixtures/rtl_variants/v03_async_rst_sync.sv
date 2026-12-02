module v03_async_rst_sync(input logic clk, arst_n, input logic [7:0] d, output logic [7:0] q);
  logic [1:0] rsync;
  always_ff @(posedge clk or negedge arst_n)
    if (!arst_n) rsync <= 2'b00; else rsync <= {rsync[0], 1'b1};
  wire rst_n = rsync[1];
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) q <= '0; else q <= d;
endmodule
