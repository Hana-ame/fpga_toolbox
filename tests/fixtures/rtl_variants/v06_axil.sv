module v06_axil(
  input logic aclk, aresetn,
  input logic [31:0] s_axi_awaddr, input logic s_axi_awvalid, output logic s_axi_awready,
  input logic [31:0] s_axi_wdata, input logic s_axi_wvalid, output logic s_axi_wready,
  output logic [1:0] s_axi_bresp, output logic s_axi_bvalid, input logic s_axi_bready,
  input logic [31:0] s_axi_araddr, input logic s_axi_arvalid, output logic s_axi_arready,
  output logic [31:0] s_axi_rdata, output logic [1:0] s_axi_rresp,
  output logic s_axi_rvalid, input logic s_axi_rready
);
  assign s_axi_awready = 1'b0; assign s_axi_wready = 1'b0;
  assign s_axi_bresp = 2'b00; assign s_axi_bvalid = 1'b0;
  assign s_axi_arready = 1'b0; assign s_axi_rdata = 32'h0;
  assign s_axi_rresp = 2'b00; assign s_axi_rvalid = 1'b0;
endmodule
