# -period 写成表达式/变量（真实工程常见）
set PERIOD 10.0
create_clock -period $PERIOD -name c [get_ports clk]
