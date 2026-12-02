module v04_cdc_good(input logic clk_a, clk_b, input logic req_a, output logic req_sync_b);
  logic s1, s2;
  always_ff @(posedge clk_b) begin s1 <= req_a; s2 <= s1; end
  assign req_sync_b = s2;
endmodule
