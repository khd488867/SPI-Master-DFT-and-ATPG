`timescale 1ns/1ps
module tb_flush;
  parameter  NCH    = 1;
  localparam NFLOPS = 403;
  localparam NEXTRA = 64;

  reg            clk = 1'b0;
  reg            scan_en = 1'b1;
  reg  [NCH-1:0] scan_in = {NCH{1'b0}};
  wire [NCH-1:0] scan_out;
  wire [31:0]    prdata;
  wire           pready, pslverr, sclk, mosi, cs, irq;

  spi_master dut (
    .clk(clk), .rst_n(1'b1),
    .apb_paddr(12'h000), .apb_psel(1'b0), .apb_penable(1'b0), .apb_pwrite(1'b0),
    .apb_pwdata(32'h0), .apb_pstrb(4'hF),
    .apb_prdata(prdata), .apb_pready(pready), .apb_pslverr(pslverr),
    .spi_sclk_o(sclk), .spi_mosi_o(mosi), .spi_miso_i(1'b0), .spi_cs_o(cs), .spi_irq_o(irq),
    .scan_en(scan_en), .scan_in(scan_in), .scan_out(scan_out));

  // repeating 0,0,1,1
  function pat(input integer i);
    pat = ((i % 4) >= 2);
  endfunction
  // 403, or 101/101/101/100
  function integer len(input integer k);
    len = (NFLOPS + NCH - 1 - k) / NCH;
  endfunction

  integer c, k, src, errors, bad;
  initial begin
    errors = 0;
    for (c = 0; c < NFLOPS / NCH + 1 + NEXTRA; c = c + 1) begin
      for (k = 0; k < NCH; k = k + 1) scan_in[k] = pat(c + k);
      #5 clk = 1'b1;
      #5 clk = 1'b0;
      for (k = 0; k < NCH; k = k + 1) begin
        src = c - len(k) + 1;
        bad = (src < 0) ? (scan_out[k] !== 1'bx) : (scan_out[k] !== pat(src + k));
        if (bad) begin
          errors = errors + 1;
          if (errors <= 10)
            $display("MISMATCH chain %0d shift %0d: scan_out=%b", k, c + 1, scan_out[k]);
        end
      end
    end
    for (k = 0; k < NCH; k = k + 1) $display("chain %0d: length %0d", k, len(k));
    if (errors == 0) $display("FLUSH: PASS (%0d chain(s), 0 mismatches)", NCH);
    else             $display("FLUSH: FAIL (%0d mismatches)", errors);
    $finish;
  end
endmodule
