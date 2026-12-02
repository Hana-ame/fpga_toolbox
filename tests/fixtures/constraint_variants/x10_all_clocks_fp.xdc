create_clock -period 10 -name sys_clk [get_ports clk]
create_clock -period 8 -name aux_clk [get_ports clk2]
set_false_path -from [all_clocks] -to [all_clocks]
