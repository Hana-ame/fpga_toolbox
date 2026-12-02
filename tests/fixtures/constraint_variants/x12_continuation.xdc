# 多行 + 注释
create_clock -period 10.000 \
  -name sys_clk \
  [get_ports clk]
set_false_path -from [get_ports "a//b"] -to [get_ports c]   # 注释里的 URL 不该被切
