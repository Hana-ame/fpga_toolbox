module v16_v2001(clk, rst_n, d, q);
  input clk, rst_n;
  input [7:0] d;
  output reg [7:0] q;
  reg [7:0] tmp;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin q <= 8'd0; tmp <= 8'd0; end
    else begin q <= tmp; tmp <= d; end
endmodule
