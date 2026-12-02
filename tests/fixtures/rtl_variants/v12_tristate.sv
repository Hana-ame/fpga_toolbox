module v12_tristate(input logic oe, input logic d, inout wire pad);
  assign pad = oe ? d : 1'bz;
endmodule
