module v11_mem(input logic clk, we, input logic [5:0] addr, input logic [31:0] wd,
               output logic [31:0] rd);
  logic [31:0] mem [0:63];
  always_ff @(posedge clk) if (we) mem[addr] <= wd;
  assign rd = mem[addr];
endmodule
