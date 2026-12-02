module v05_cdc_bad_bus(input logic clk_a, clk_b, input logic [7:0] cnt_a, output logic [7:0] cnt_b);
  always_ff @(posedge clk_b) cnt_b <= cnt_a;
endmodule
