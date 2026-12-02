create_clock -period 10 -name sys_clk [get_ports clk]
set_input_delay -clock missing_clk 2.0 [get_ports din]
