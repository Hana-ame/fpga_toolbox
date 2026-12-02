module v07_apb(
  input logic pclk, presetn,
  input logic [31:0] paddr, input logic psel, penable, pwrite,
  input logic [31:0] pwdata, output logic [31:0] prdata, output logic pready, pslverr
);
  assign prdata = 32'h0; assign pready = 1'b1; assign pslverr = 1'b0;
endmodule
