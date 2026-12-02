# 真实 Vivado XDC：set_clock_groups 只写部分时钟（漏掉一个）
create_clock -period 10 -name clkA [get_ports clk_a]
create_clock -period 8  -name clkB [get_ports clk_b]
create_clock -period 5  -name clkC [get_ports clk_c]
set_clock_groups -asynchronous -group [get_clocks clkA] -group [get_clocks clkB]
