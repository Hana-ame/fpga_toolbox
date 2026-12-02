package v15_pkg;
  typedef struct packed { logic [7:0] lo; logic [7:0] hi; } pair_t;
  function automatic logic [15:0] pack(input pair_t p); return {p.hi, p.lo}; endfunction
endpackage
module v15_func_struct(input logic [15:0] d, output logic [15:0] q);
  import v15_pkg::*;
  pair_t p;
  assign p = '{lo: d[7:0], hi: d[15:8]};
  assign q = pack(p);
endmodule
