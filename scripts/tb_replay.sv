// tb_replay.sv - replay ATPG patterns through the scan chains of spi_master_scan<N>.v
// iverilog: -Ptb_replay.NCH=<1|4> -Ptb_replay.NPAT=<patterns>     vvp: +DIR=<make_replay.py output>
// Per pattern: shift in (scan_en=1), apply inputs with scan_en=0, compare outputs,
// one capture clock, then shift out and compare while the next pattern shifts in.
`timescale 1ns/1ps
module tb_replay;
  parameter  NCH    = 1;
  parameter  NPAT   = 1;
  localparam NFLOPS = 403;
  localparam LMAX   = (NFLOPS + NCH - 1) / NCH;
  localparam W      = NCH * LMAX;

  reg  [51:0]    pi_mem     [0:NPAT-1];
  reg  [37:0]    po_mem     [0:NPAT-1];
  reg  [W-1:0]   load_mem   [0:NPAT-1];
  reg  [W-1:0]   unload_mem [0:NPAT-1];

  reg            clk = 1'b0;
  reg            scan_en = 1'b1;
  reg  [NCH-1:0] scan_in = {NCH{1'b0}};
  wire [NCH-1:0] scan_out;
  reg  [51:0]    pi = 52'h0;
  wire [37:0]    po;

  spi_master dut (
    .clk(clk), .rst_n(1'b1),
    .apb_paddr(pi[11:0]), .apb_psel(pi[12]), .apb_penable(pi[13]), .apb_pwrite(pi[14]),
    .apb_pwdata(pi[46:15]), .apb_pstrb(pi[50:47]), .spi_miso_i(pi[51]),
    .apb_prdata(po[31:0]), .apb_pready(po[32]), .apb_pslverr(po[33]),
    .spi_sclk_o(po[34]), .spi_mosi_o(po[35]), .spi_cs_o(po[36]), .spi_irq_o(po[37]),
    .scan_en(scan_en), .scan_in(scan_in), .scan_out(scan_out));

  string        dir;
  reg [W-1:0]   ld, ul;
  reg [37:0]    pe;
  integer       p, c, k, b, cycles, compares, po_bad, so_bad, pat_bad, bad_now;

  task pulse; begin #1 clk = 1'b1; #5 clk = 1'b0; cycles = cycles + 1; end endtask

  initial begin
    if (!$value$plusargs("DIR=%s", dir)) begin $display("REPLAY: FAIL (no +DIR)"); $finish; end
    $readmemb({dir, "/pi.mem"},     pi_mem);
    $readmemb({dir, "/po.mem"},     po_mem);
    $readmemb({dir, "/load.mem"},   load_mem);
    $readmemb({dir, "/unload.mem"}, unload_mem);
    cycles = 0; compares = 0; po_bad = 0; so_bad = 0; pat_bad = 0; bad_now = 0;

    for (p = 0; p <= NPAT; p = p + 1) begin
      scan_en = 1'b1;
      ld = (p < NPAT) ? load_mem[p] : {W{1'b0}};
      ul = (p > 0) ? unload_mem[p-1] : {W{1'bx}};
      for (c = 0; c < LMAX; c = c + 1) begin
        for (k = 0; k < NCH; k = k + 1) scan_in[k] = ld[c*NCH + k];
        #4;
        for (k = 0; k < NCH; k = k + 1)
          if (ul[c*NCH + k] !== 1'bx) begin
            compares = compares + 1;
            if (scan_out[k] !== ul[c*NCH + k]) begin
              so_bad = so_bad + 1; bad_now = 1;
              if (po_bad + so_bad <= 10)
                $display("MISMATCH pattern %0d chain %0d position %0d: got %b expected %b",
                         p-1, k, (NFLOPS + NCH - 1 - k)/NCH - 1 - c, scan_out[k], ul[c*NCH + k]);
            end
          end
        pulse;
      end
      pat_bad = pat_bad + bad_now; bad_now = 0;
      if (p < NPAT) begin
        scan_en = 1'b0;
        pi = pi_mem[p];
        pe = po_mem[p];
        #4;
        for (b = 0; b < 38; b = b + 1) begin
          compares = compares + 1;
          if (po[b] !== pe[b]) begin
            po_bad = po_bad + 1; bad_now = 1;
            if (po_bad + so_bad <= 10)
              $display("MISMATCH pattern %0d output bit %0d: got %b expected %b", p, b, po[b], pe[b]);
          end
        end
        pulse;                                   // capture
      end
    end
    $display("patterns %0d  chains %0d  cycles %0d  compares %0d", NPAT, NCH, cycles, compares);
    $display("output mismatches %0d  scan-out mismatches %0d  failing patterns %0d", po_bad, so_bad, pat_bad);
    if (compares != NPAT * (NFLOPS + 38)) $display("REPLAY: FAIL (wrong number of compares)");
    else if (po_bad + so_bad == 0)        $display("REPLAY: PASS (0 mismatches)");
    else                                  $display("REPLAY: FAIL (%0d mismatches)", po_bad + so_bad);
    $finish;
  end
endmodule
