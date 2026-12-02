module v10_fsm(input logic clk, rst_n, go, done, output logic [1:0] state);
  typedef enum logic [1:0] {IDLE=2'd0, RUN=2'd1, DONE=2'd2} st_t;
  st_t s, n;
  always_comb begin
    n = s;
    case (s)
      IDLE: if (go) n = RUN;
      RUN:  if (done) n = DONE;
      DONE: n = IDLE;
      default: n = IDLE;
    endcase
  end
  always_ff @(posedge clk) if (!rst_n) s <= IDLE; else s <= n;
  assign state = s;
endmodule
