module v19_gray_cdc(input logic clk_a, clk_b, input logic [7:0] cnt_a, output logic [7:0] cnt_b);
  logic [7:0] gray_a, s1, s2;
  assign gray_a = cnt_a ^ (cnt_a >> 1);
  always_ff @(posedge clk_b) begin s1 <= gray_a; s2 <= s1; end
  assign cnt_b = s2;
endmodule
