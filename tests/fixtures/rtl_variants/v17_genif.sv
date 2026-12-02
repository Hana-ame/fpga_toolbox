module v17_genif #(parameter USE_DP = 1) (input logic clk, d, output logic q);
  generate
    if (USE_DP == 1) begin : g_dp
      logic s1, s2;
      always_ff @(posedge clk) begin s1 <= d; s2 <= s1; end
      assign q = s2;
    end else begin : g_sp
      logic s1;
      always_ff @(posedge clk) s1 <= d;
      assign q = s1;
    end
  endgenerate
endmodule
