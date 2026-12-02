module v02_sync_rst(input logic clk, rst_n, input logic [7:0] d, output logic [7:0] q);
  always_ff @(posedge clk) if (!rst_n) q <= '0; else q <= d;
endmodule
