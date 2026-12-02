# ============ Clocks ============
create_clock -period 10.000 -name sys_clk      [get_ports clk]
create_clock -period 8.000  -name pcie_clk     [get_ports pcie_refclk_p]

create_generated_clock -name sys_clk_div2 -source [get_ports clk] -divide_by 2 [get_pins u_div/Q]

# ---------- CDC ----------
set_clock_groups -asynchronous \
  -group [get_clocks sys_clk] \
  -group [get_clocks pcie_clk]

# I/O timing
set_input_delay  -clock sys_clk  2.0 [get_ports din[*]]
set_output_delay -clock sys_clk  2.0 [get_ports dout[*]]

# Async reset
set_false_path -from [get_ports rst_ni]

# Multicycle
set_multicycle_path -setup 2 -from [get_clocks sys_clk] -to [get_clocks sys_clk]
