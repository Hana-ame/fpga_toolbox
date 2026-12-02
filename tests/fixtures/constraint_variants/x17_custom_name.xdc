create_clock -period 10 -name my_internal_clock_name [get_ports clk]
set_input_delay -clock my_internal_clock_name 2.0 [get_ports din]
