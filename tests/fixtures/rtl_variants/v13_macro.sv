`define WIDTH 16
`define MAX(a,b) ((a)>(b)?(a):(b))
module v13_macro(input logic [`WIDTH-1:0] a, b, output logic [`WIDTH-1:0] y);
`ifdef USE_MAX
  assign y = `MAX(a, b);
`else
  assign y = a + b;
`endif
endmodule
