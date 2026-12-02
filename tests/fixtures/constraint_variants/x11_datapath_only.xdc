create_clock -period 10 -name sys_clk [get_ports clk]
set_max_delay -datapath_only 5 [get_ports din]
