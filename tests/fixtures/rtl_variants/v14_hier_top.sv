module v14_leaf(input logic clk, d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module v14_hier_top(input logic clk, d, output logic q, q2);
  logic mid;
  v14_leaf u0(.clk(clk), .d(d), .q(mid));
  v14_leaf u1(.clk(clk), .d(mid), .q(q));
  assign q2 = mid;
endmodule
