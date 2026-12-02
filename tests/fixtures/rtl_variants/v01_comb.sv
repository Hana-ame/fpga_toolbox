module v01_comb(input logic [7:0] a, b, input logic sel, output logic [7:0] y);
  always_comb y = sel ? a : b;
endmodule
