create_clock -period 5 -name core_clk [get_ports clk]
set_clock_uncertainty 0.1 [get_clocks core_clk]
set_false_path -from [get_ports rst_n]
