module v09_param_gen #(parameter N = 4, W = 8) (
  input logic clk, input logic [N*W-1:0] din, output logic [N*W-1:0] dout
);
  genvar i;
  generate for (i = 0; i < N; i = i + 1) begin : g_reg
    logic [W-1:0] r;
    always_ff @(posedge clk) r <= din[i*W +: W];
    assign dout[i*W +: W] = r;
  end endgenerate
endmodule
