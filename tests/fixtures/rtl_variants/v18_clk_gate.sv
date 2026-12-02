module v18_clk_gate(input logic clk, en, input logic [7:0] d, output logic [7:0] q);
  logic gclk;
  assign gclk = clk & en;
  always_ff @(posedge gclk) q <= d;
endmodule
