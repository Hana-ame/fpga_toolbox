create_clock -period 10.000 -name sys_clk [get_ports clk]
set_input_delay -clock sys_clk 2.0 [get_ports din]
set_output_delay -clock sys_clk 2.0 [get_ports dout]
