import sys
sys.path.insert(0, "/tmp/real_ftb")
from fpga_toolbox import call_tool
script, backend = sys.argv[1], sys.argv[2]
r = call_tool("run_sim", {"sim_script": script, "backend": backend})
out = (r.get("data") or {}).get("stdout_tail") or ""
print(out)
