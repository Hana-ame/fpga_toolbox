interface axi_lite_if #(parameter AW = 32, DW = 32) (input logic clk, rst_n);
  logic [AW-1:0] awaddr; logic awvalid, awready;
  logic [DW-1:0] wdata;  logic wvalid, wready;
  modport master (output awaddr, awvalid, wdata, wvalid, input awready, wready);
  modport slave  (input awaddr, awvalid, wdata, wvalid, output awready, wready);
endinterface

module v08_iface(axi_lite_if.slave s);
  assign s.awready = 1'b0; assign s.wready = 1'b0;
endmodule
