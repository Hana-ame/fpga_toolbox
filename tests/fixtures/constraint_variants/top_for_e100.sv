// E100（create_clock 目标端口不存在）检查所需的 RTL 顶层。
// 端口名刻意是 clk / clk2 / clk3 / din / dout / rst_n，
// 于是 x03_typo_port.xdc 的 `[get_ports clkk]` 必然拼错。
module top_for_e100(
  input  logic clk, clk2, clk3,
  input  logic rst_n,
  input  logic [7:0] din,
  output logic [7:0] dout
);
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) dout <= '0; else dout <= din;
endmodule
