create_clock -period 10 -name sys_clk [get_ports clk]
create_generated_clock -name gen_clk -divide_by 2 [get_pins div_reg/Q]
