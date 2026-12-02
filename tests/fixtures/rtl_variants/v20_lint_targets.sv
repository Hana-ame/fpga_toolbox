module v20_lint_targets(input logic clk, input logic [3:0] d, output logic [3:0] q);
  always_ff @(posedge clk)
    if (d[0]) q <= d;
  logic a;
  assign a = 1'b0;
  assign a = 1'b1;      // 多驱动，应被 lint 报
endmodule
