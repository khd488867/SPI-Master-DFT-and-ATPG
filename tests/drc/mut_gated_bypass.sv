//==========================================================
// spi_master.sv
// 1TOPS Secure RISC-V SoC (Aether)
// SPI Master Controller - APB Slave
// Silicon-Grade Synthesizable SystemVerilog RTL
//
// SELF-CONTAINED: no `include, no package, no other modules.
//
// Key behavioral guarantee (chaining):
//   The FSM auto-drains the TX FIFO without requiring
//   additional software START pulses. Once started,
//   consecutive FIFO entries transfer back-to-back.
//   start_req is consumed only to move from ST_IDLE;
//   ST_DONE chains directly to ST_CS_ASSERT whenever
//   tx_empty=0 and reg_enable=1, regardless of start_req.
//
// Register Map (APB byte offset within 4 KB slot):
//   0x000 CTRL       RW  [8:0]
//   0x004 STATUS     RO  [6:0]  sticky done/error clear on read
//   0x008 CLKDIV     RW  [15:0] write blocked while busy
//   0x00C TXDATA     WO  push to TX FIFO
//   0x010 RXDATA     RO  pop from RX FIFO (right-justified)
//   0x014 IRQ_EN     RW  [3:0]
//   0x018 IRQ_STATUS RW1C [3:0]
//
// CTRL fields:
//   [0]     enable
//   [1]     start       (write-1 accepted if enable=1 and idle)
//   [2]     cpol
//   [3]     cpha
//   [4]     lsb_first
//   [6:5]   frame_size  00=8b 01=16b 10=24b 11=32b
//   [7]     manual_cs_en
//   [8]     cs_value    (manual CS level)
//
// STATUS fields:
//   [0] busy    [1] tx_empty  [2] tx_full
//   [3] rx_empty [4] rx_full  [5] done     [6] error
//
// RX accumulation convention:
//   MSB-first: shift-left  -> result in rx_sr[n-1:0]
//   LSB-first: shift-right -> result in rx_sr[31:32-n]
//   Both right-justified to [n-1:0] before storing in FIFO
//
// MISO synchronizer latency:
//   Two-FF: valid for div >= 1 (half-period >= 2 sys_clk).
//   div=0 is TX-only; MISO RX undefined at that speed.
//
// APB4 byte strobes:
//   apb_pstrb is a REAL input. It must be driven. Tie it to 4'hF
//   for a full-word master (or in a testbench that does not model
//   strobes). An unconnected pstrb is high-Z in RTL simulation and
//   is treated as "no lane strobed", so writes are ignored.
//==========================================================

module spi_master (
    input  logic        clk,
    input  logic        rst_n,

    // APB slave
    input  logic [11:0] apb_paddr,
    input  logic        apb_psel,
    input  logic        apb_penable,
    input  logic        apb_pwrite,
    input  logic [31:0] apb_pwdata,
    input  logic [3:0]  apb_pstrb,      // tie to 4'hF if unused

    output logic [31:0] apb_prdata,
    output logic        apb_pready,
    output logic        apb_pslverr,

    // SPI bus
    output logic        spi_sclk_o,
    output logic        spi_mosi_o,
    input  logic        spi_miso_i,
    output logic        spi_cs_o,

    // Interrupt -> PLIC
    output logic        spi_irq_o,
    output logic        dbg_o,
    input  logic        test_enable
);

    //======================================================
    // Local parameters
    //======================================================

    localparam int FIFO_DEPTH = 4;
    localparam int FIFO_PTR_W = $clog2(FIFO_DEPTH);   // 2

    // Count value that means "full" = 2^FIFO_PTR_W = FIFO_DEPTH.
    // Built from a concatenation instead of a size cast.
    localparam logic [FIFO_PTR_W:0] FIFO_FULL_CNT = {1'b1, {FIFO_PTR_W{1'b0}}};

    localparam logic [15:0] DEF_DIV = 16'd4;

    localparam logic [1:0] FS_8  = 2'b00;
    localparam logic [1:0] FS_16 = 2'b01;
    localparam logic [1:0] FS_24 = 2'b10;
    localparam logic [1:0] FS_32 = 2'b11;

    localparam logic [11:0] A_CTRL       = 12'h000;
    localparam logic [11:0] A_STATUS     = 12'h004;
    localparam logic [11:0] A_CLKDIV     = 12'h008;
    localparam logic [11:0] A_TXDATA     = 12'h00C;
    localparam logic [11:0] A_RXDATA     = 12'h010;
    localparam logic [11:0] A_IRQ_EN     = 12'h014;
    localparam logic [11:0] A_IRQ_STATUS = 12'h018;

    //======================================================
    // FSM
    //======================================================

    typedef enum logic [2:0] {
        ST_IDLE        = 3'b000,
        ST_CS_ASSERT   = 3'b001,
        ST_TRANSFER    = 3'b010,
        ST_CS_DEASSERT = 3'b011,
        ST_DONE        = 3'b100
    } spi_state_t;

    // fsm_encoding="none": stop Yosys re-encoding the state to one-hot,
    // so flop count and scan-chain lengths stay deterministic.
    (* fsm_encoding = "none" *) spi_state_t state_q;
    spi_state_t state_d;

    //======================================================
    // Register file
    //======================================================

    logic        reg_enable;
    logic        reg_cpol;
    logic        reg_cpha;
    logic        reg_lsb_first;
    logic [1:0]  reg_frame_size;
    logic        reg_manual_cs_en;
    logic        reg_cs_value;
    logic [15:0] reg_clk_div;

    logic        reg_tx_empty_irq_en;
    logic        reg_rx_ready_irq_en;
    logic        reg_done_irq_en;
    logic        reg_error_irq_en;

    logic        irq_tx_empty;
    logic        irq_rx_ready;
    logic        irq_done;
    logic        irq_error;

    logic        status_busy;
    logic        status_done_sticky;
    logic        status_error;

    // start_req: single-cycle pulse from SW; only used to leave ST_IDLE
    logic        start_req;
    logic        start_taken;

    //======================================================
    // TX FIFO - 4 x 32-bit, binary-counter pointers
    //======================================================

    logic [31:0]         tx_mem [0:FIFO_DEPTH-1];
    logic [FIFO_PTR_W:0] tx_wptr;
    logic [FIFO_PTR_W:0] tx_rptr;
    logic [FIFO_PTR_W:0] tx_cnt;
    logic                tx_empty;
    logic                tx_full;
    logic                tx_push;
    logic                tx_pop;
    logic [31:0]         tx_rdata;
    logic [31:0]         tx_wdata;

    //======================================================
    // RX FIFO - 4 x 32-bit
    //======================================================

    logic [31:0]         rx_mem [0:FIFO_DEPTH-1];
    logic [FIFO_PTR_W:0] rx_wptr;
    logic [FIFO_PTR_W:0] rx_rptr;
    logic [FIFO_PTR_W:0] rx_cnt;
    logic                rx_empty;
    logic                rx_full;
    logic                rx_push;
    logic                rx_pop;
    logic [31:0]         rx_rdata;
    logic [31:0]         rx_push_data;
    logic                rx_overflow;

    //======================================================
    // Clock divider / shift engine
    //======================================================

    logic [15:0] div_ctr;
    logic        sclk_tick;
    logic        sclk_phase;   // 0=leading tick, 1=trailing tick

    logic [31:0] tx_sr;
    logic [31:0] rx_sr;
    logic [4:0]  bit_ctr;
    logic [4:0]  frame_bits_m1;
    logic        shift_active;
    logic        last_bit;

    logic        sclk_q;
    logic        mosi_q;
    logic        cs_q;

    logic        miso_s0;
    logic        miso_s1;

    //======================================================
    // APB decode
    //======================================================

    logic apb_wr;
    logic apb_rd;

    assign apb_wr      = apb_psel & apb_penable &  apb_pwrite;
    assign apb_rd      = apb_psel & apb_penable & ~apb_pwrite;
    assign apb_pready  = 1'b1;
    assign apb_pslverr = 1'b0;

    //======================================================
    // APB4 byte strobes
    //
    // Plain wire, fully synthesizable (no !== case-equality).
    // Register fields are gated by the byte lane they live in:
    //   CTRL bits [7:0] and IRQ_EN bits [3:0] -> lane 0
    //   CTRL cs_value (bit 8) and CLKDIV[15:8] -> lane 1
    //======================================================

    logic [3:0] strb;
    assign strb = apb_pstrb;

    //======================================================
    // FIFO arithmetic
    //======================================================

    assign tx_cnt   = tx_wptr - tx_rptr;
    assign tx_empty = (tx_wptr == tx_rptr);
    assign tx_full  = (tx_cnt == FIFO_FULL_CNT);
    assign tx_rdata = tx_mem[tx_rptr[FIFO_PTR_W-1:0]];

    assign rx_cnt   = rx_wptr - rx_rptr;
    assign rx_empty = (rx_wptr == rx_rptr);
    assign rx_full  = (rx_cnt == FIFO_FULL_CNT);
    assign rx_rdata = rx_mem[rx_rptr[FIFO_PTR_W-1:0]];

    //======================================================
    // Frame size decode
    //======================================================

    always_comb begin : frame_decode
        case (reg_frame_size)
            FS_8:    frame_bits_m1 = 5'd7;
            FS_16:   frame_bits_m1 = 5'd15;
            FS_24:   frame_bits_m1 = 5'd23;
            default: frame_bits_m1 = 5'd31;
        endcase
    end

    //======================================================
    // APB write
    //======================================================

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            reg_enable          <= 1'b0;
            reg_cpol            <= 1'b0;
            reg_cpha            <= 1'b0;
            reg_lsb_first       <= 1'b0;
            reg_frame_size      <= FS_8;
            reg_manual_cs_en    <= 1'b0;
            reg_cs_value        <= 1'b1;
            reg_clk_div         <= DEF_DIV;
            reg_tx_empty_irq_en <= 1'b0;
            reg_rx_ready_irq_en <= 1'b0;
            reg_done_irq_en     <= 1'b0;
            reg_error_irq_en    <= 1'b0;
            start_req           <= 1'b0;
        end else begin
            if (start_taken)
                start_req <= 1'b0;

            if (apb_wr) begin
                case (apb_paddr)
                    A_CTRL: begin
                        // Bits [7:0] live in byte lane 0. A store that does not
                        // strobe that lane must not start a transfer or change
                        // the mode.
                        if (strb[0]) begin
                            reg_enable       <= apb_pwdata[0];
                            if (apb_pwdata[1] && apb_pwdata[0] && !status_busy)
                                start_req    <= 1'b1;
                            reg_cpol         <= apb_pwdata[2];
                            reg_cpha         <= apb_pwdata[3];
                            reg_lsb_first    <= apb_pwdata[4];
                            reg_frame_size   <= apb_pwdata[6:5];
                            reg_manual_cs_en <= apb_pwdata[7];
                        end
                        // cs_value is bit 8 - byte lane 1.
                        if (strb[1])
                            reg_cs_value <= apb_pwdata[8];
                    end
                    A_CLKDIV: begin
                        if (!status_busy) begin
                            if (strb[0]) reg_clk_div[ 7:0] <= apb_pwdata[ 7:0];
                            if (strb[1]) reg_clk_div[15:8] <= apb_pwdata[15:8];
                        end
                    end
                    A_TXDATA: ;
                    A_IRQ_EN: begin
                        if (strb[0]) begin
                            reg_tx_empty_irq_en <= apb_pwdata[0];
                            reg_rx_ready_irq_en <= apb_pwdata[1];
                            reg_done_irq_en     <= apb_pwdata[2];
                            reg_error_irq_en    <= apb_pwdata[3];
                        end
                    end
                    default: ;
                endcase
            end
        end
    end

    //======================================================
    // APB read
    //======================================================

    always_comb begin : apb_read_mux
        apb_prdata = 32'h0;
        if (apb_rd) begin
            case (apb_paddr)
                A_CTRL: apb_prdata = {
                    23'b0, reg_cs_value, reg_manual_cs_en,
                    reg_frame_size, reg_lsb_first,
                    reg_cpha, reg_cpol, 1'b0, reg_enable};
                A_STATUS: apb_prdata = {
                    25'b0, status_error, status_done_sticky,
                    rx_full, rx_empty, tx_full, tx_empty, status_busy};
                A_CLKDIV:     apb_prdata = {16'b0, reg_clk_div};
                A_TXDATA:     apb_prdata = 32'h0;
                A_RXDATA:     apb_prdata = rx_empty ? 32'h0 : rx_rdata;
                A_IRQ_EN:     apb_prdata = {28'b0, reg_error_irq_en,
                                            reg_done_irq_en,
                                            reg_rx_ready_irq_en,
                                            reg_tx_empty_irq_en};
                A_IRQ_STATUS: apb_prdata = {28'b0, irq_error,
                                            irq_done, irq_rx_ready,
                                            irq_tx_empty};
                default:      apb_prdata = 32'h0;
            endcase
        end
    end

    //======================================================
    // TX FIFO - push / pop
    //======================================================

    // A write that strobes no byte carries no data and must not push a word.
    assign tx_push = apb_wr && (apb_paddr == A_TXDATA) && !tx_full &&
                     (strb != 4'h0);
    assign tx_pop  = (state_q == ST_CS_ASSERT) && !tx_empty;

    // Write-only data register: unstrobed byte lanes are stored as zero.
    // (Replaces the old apply_wstrb() function - plain wire logic.)
    assign tx_wdata = {strb[3] ? apb_pwdata[31:24] : 8'h00,
                       strb[2] ? apb_pwdata[23:16] : 8'h00,
                       strb[1] ? apb_pwdata[15: 8] : 8'h00,
                       strb[0] ? apb_pwdata[ 7: 0] : 8'h00};

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            tx_wptr <= '0;
        end else if (tx_push) begin
            tx_wptr <= tx_wptr + 1'b1;
        end
    end

    // Memory array: no reset, separate block so it maps to flops + enable.
    always_ff @(posedge clk) begin
        if (tx_push)
            tx_mem[tx_wptr[FIFO_PTR_W-1:0]] <= tx_wdata;
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            tx_rptr <= '0;
        end else if (tx_pop) begin
            tx_rptr <= tx_rptr + 1'b1;
        end
    end

    //======================================================
    // RX FIFO - push / pop
    //
    // Right-justify rx_sr before storing:
    //   MSB-first: result in rx_sr[n-1:0]  -> extract [n-1:0]
    //   LSB-first: result in rx_sr[31:32-n]-> shift down to [n-1:0]
    //======================================================

    assign rx_push = (state_q == ST_DONE);

    assign rx_push_data =
        (!reg_lsb_first) ?
            ((reg_frame_size == FS_8)  ? {24'h0, rx_sr[ 7:0]} :
             (reg_frame_size == FS_16) ? {16'h0, rx_sr[15:0]} :
             (reg_frame_size == FS_24) ? { 8'h0, rx_sr[23:0]} :
                                                  rx_sr) :
            ((reg_frame_size == FS_8)  ? {24'h0, rx_sr[31:24]} :
             (reg_frame_size == FS_16) ? {16'h0, rx_sr[31:16]} :
             (reg_frame_size == FS_24) ? { 8'h0, rx_sr[31: 8]} :
                                                  rx_sr);

    assign rx_overflow = rx_push && rx_full;

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            rx_wptr <= '0;
        end else if (rx_push && !rx_full) begin
            rx_wptr <= rx_wptr + 1'b1;
        end
    end

    always_ff @(posedge clk) begin
        if (rx_push && !rx_full)
            rx_mem[rx_wptr[FIFO_PTR_W-1:0]] <= rx_push_data;
    end

    assign rx_pop = apb_rd && (apb_paddr == A_RXDATA) && !rx_empty;

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            rx_rptr <= '0;
        end else if (rx_pop) begin
            rx_rptr <= rx_rptr + 1'b1;
        end
    end

    //======================================================
    // Clock divider - glitch-free
    //======================================================

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            div_ctr   <= 16'h0;
            sclk_tick <= 1'b0;
        end else if (shift_active) begin
            if (div_ctr == reg_clk_div) begin
                div_ctr   <= 16'h0;
                sclk_tick <= 1'b1;
            end else begin
                div_ctr   <= div_ctr + 1'b1;
                sclk_tick <= 1'b0;
            end
        end else begin
            div_ctr   <= 16'h0;
            sclk_tick <= 1'b0;
        end
    end

    //======================================================
    // SCLK phase tracker
    //======================================================

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            sclk_phase <= 1'b0;
        end else if (shift_active && sclk_tick) begin
            sclk_phase <= ~sclk_phase;
        end else if (!shift_active) begin
            sclk_phase <= 1'b0;
        end
    end

    assign shift_active = (state_q == ST_TRANSFER);
    assign status_busy  = (state_q != ST_IDLE);

    assign last_bit    = sclk_tick & shift_active &
                         (sclk_phase == 1'b1)     &
                         (bit_ctr == frame_bits_m1);

    //======================================================
    // Main FSM - sequential
    //======================================================

    always_ff @(posedge clk) begin
        if (!rst_n) state_q <= ST_IDLE;
        else        state_q <= state_d;
    end

    //======================================================
    // Main FSM - combinational
    //
    // Chaining policy (FIX for back-to-back deadlock):
    //   ST_IDLE    : requires start_req to begin first transfer
    //   ST_DONE    : auto-chains to ST_CS_ASSERT if tx_empty=0
    //                and reg_enable=1, WITHOUT needing start_req.
    //                This drains the FIFO automatically.
    //======================================================

    always_comb begin : fsm_next
        state_d     = state_q;
        start_taken = 1'b0;

        case (state_q)
            ST_IDLE: begin
                // start_req needed to leave IDLE for first transfer
                if (start_req && !tx_empty && reg_enable) begin
                    state_d     = ST_CS_ASSERT;
                    start_taken = 1'b1;
                end
            end

            ST_CS_ASSERT:
                state_d = ST_TRANSFER;

            ST_TRANSFER:
                if (last_bit) state_d = ST_CS_DEASSERT;

            ST_CS_DEASSERT:
                state_d = ST_DONE;

            ST_DONE: begin
                // Auto-chain: no start_req needed for subsequent frames
                if (!tx_empty && reg_enable)
                    state_d = ST_CS_ASSERT;
                else
                    state_d = ST_IDLE;
            end

            default:
                state_d = ST_IDLE;
        endcase
    end

    //======================================================
    // First-bit combinational mux
    // Reads tx_rdata (pre-pop, combinationally correct this
    // cycle) to pre-drive MOSI at ST_CS_ASSERT before the
    // shift register FF loads the new value.
    //======================================================

    logic [31:0] tx_aligned;
    logic        first_bit;

    assign tx_aligned =
        (reg_frame_size == FS_8)  ? {tx_rdata[ 7:0], 24'h0} :
        (reg_frame_size == FS_16) ? {tx_rdata[15:0], 16'h0} :
        (reg_frame_size == FS_24) ? {tx_rdata[23:0],  8'h0} :
                                     tx_rdata;

    assign first_bit = reg_lsb_first ? tx_rdata[0] : tx_aligned[31];

    //======================================================
    // Next-bit: pre-shift value for MOSI trailing-edge drive
    // MOSI and tx_sr FFs both update on the same posedge.
    // MOSI reads pre-shift tx_sr values to drive the next bit.
    //======================================================

    logic next_bit;
    assign next_bit = reg_lsb_first ? tx_sr[1] : tx_sr[30];

    //======================================================
    // Shift register
    //======================================================

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            tx_sr   <= 32'h0;
            rx_sr   <= 32'h0;
            bit_ctr <= 5'h0;
        end else begin

            if (state_q == ST_CS_ASSERT) begin
                bit_ctr <= 5'h0;
                rx_sr   <= 32'h0;
                tx_sr   <= reg_lsb_first ? tx_rdata : tx_aligned;
            end

            else if (state_q == ST_TRANSFER && sclk_tick) begin

                if (sclk_phase == 1'b0) begin
                    // Leading-edge tick
                    if (!reg_cpha) begin
                        // CPHA=0: sample MISO on leading
                        rx_sr <= reg_lsb_first ?
                                 {miso_s1, rx_sr[31:1]} :
                                 {rx_sr[30:0], miso_s1};
                    end else begin
                        // CPHA=1: shift TX on leading
                        tx_sr <= reg_lsb_first ?
                                 {1'b0, tx_sr[31:1]} :
                                 {tx_sr[30:0], 1'b0};
                    end
                end else begin
                    // Trailing-edge tick
                    if (!reg_cpha) begin
                        // CPHA=0: shift TX on trailing
                        tx_sr <= reg_lsb_first ?
                                 {1'b0, tx_sr[31:1]} :
                                 {tx_sr[30:0], 1'b0};
                        if (!last_bit) bit_ctr <= bit_ctr + 1'b1;
                    end else begin
                        // CPHA=1: sample MISO on trailing
                        rx_sr <= reg_lsb_first ?
                                 {miso_s1, rx_sr[31:1]} :
                                 {rx_sr[30:0], miso_s1};
                        if (!last_bit) bit_ctr <= bit_ctr + 1'b1;
                    end
                end

            end
        end
    end

    //======================================================
    // SCLK output - registered, no glitch path
    //======================================================

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            sclk_q <= 1'b0;
        end else begin
            case (state_q)
                ST_IDLE, ST_CS_ASSERT,
                ST_CS_DEASSERT, ST_DONE:
                    sclk_q <= reg_cpol;
                ST_TRANSFER:
                    if (sclk_tick) sclk_q <= ~sclk_q;
                default:
                    sclk_q <= reg_cpol;
            endcase
        end
    end

    assign spi_sclk_o = sclk_q;

    //======================================================
    // MOSI output - registered
    //======================================================

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            mosi_q <= 1'b0;
        end else begin

            if (state_q == ST_CS_ASSERT) begin
                mosi_q <= reg_cpha ? 1'b0 : first_bit;
            end

            else if (state_q == ST_TRANSFER && sclk_tick) begin
                if (sclk_phase == 1'b0) begin
                    // Leading tick
                    if (reg_cpha)
                        mosi_q <= reg_lsb_first ? tx_sr[0] : tx_sr[31];
                    // CPHA=0: hold
                end else begin
                    // Trailing tick
                    if (!reg_cpha)
                        mosi_q <= last_bit ? 1'b0 : next_bit;
                    // CPHA=1: hold
                end
            end

            else if (state_q == ST_IDLE        ||
                     state_q == ST_CS_DEASSERT  ||
                     state_q == ST_DONE) begin
                mosi_q <= 1'b0;
            end
        end
    end

    assign spi_mosi_o = mosi_q;

    //======================================================
    // MISO two-FF synchronizer
    //======================================================

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            miso_s0 <= 1'b0;
            miso_s1 <= 1'b0;
        end else begin
            miso_s0 <= spi_miso_i;
            miso_s1 <= miso_s0;
        end
    end

    //======================================================
    // CS output - registered
    //======================================================

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            cs_q <= 1'b1;
        end else begin
            if (reg_manual_cs_en) begin
                cs_q <= reg_cs_value;
            end else begin
                case (state_q)
                    ST_CS_ASSERT, ST_TRANSFER,
                    ST_CS_DEASSERT: cs_q <= 1'b0;
                    default:        cs_q <= 1'b1;
                endcase
            end
        end
    end

    assign spi_cs_o = cs_q;

    //======================================================
    // STATUS - done_sticky and error (cleared on STATUS read)
    //======================================================

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            status_done_sticky <= 1'b0;
            status_error       <= 1'b0;
        end else begin
            if (state_q == ST_DONE)
                status_done_sticky <= 1'b1;
            if ((apb_wr && (apb_paddr == A_TXDATA) && tx_full) ||
                rx_overflow)
                status_error <= 1'b1;
            if (apb_rd && (apb_paddr == A_STATUS)) begin
                status_done_sticky <= 1'b0;
                status_error       <= 1'b0;
            end
        end
    end

    //======================================================
    // IRQ_STATUS - W1C, edge-sensitive set
    //======================================================

    logic rx_empty_q;
    logic rx_ready_edge;
    logic error_event;

    always_ff @(posedge clk) begin
        if (!rst_n) rx_empty_q <= 1'b1;
        else        rx_empty_q <= rx_empty;
    end

    assign rx_ready_edge = rx_empty_q & ~rx_empty;
    assign error_event   = (apb_wr && (apb_paddr == A_TXDATA) && tx_full)
                           || rx_overflow;

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            irq_tx_empty <= 1'b0;
            irq_rx_ready <= 1'b0;
            irq_done     <= 1'b0;
            irq_error    <= 1'b0;
        end else begin
            // Set (edge/event-triggered)
            if (tx_empty && status_busy) irq_tx_empty <= 1'b1;
            if (rx_ready_edge)           irq_rx_ready <= 1'b1;
            if (state_q == ST_DONE)      irq_done     <= 1'b1;
            if (error_event)             irq_error    <= 1'b1;

            // W1C clear - last assignment wins. All four flags live in byte
            // lane 0, so a store that does not strobe that lane clears nothing.
            if (apb_wr && (apb_paddr == A_IRQ_STATUS) && strb[0]) begin
                if (apb_pwdata[0]) irq_tx_empty <= 1'b0;
                if (apb_pwdata[1]) irq_rx_ready <= 1'b0;
                if (apb_pwdata[2]) irq_done     <= 1'b0;
                if (apb_pwdata[3]) irq_error    <= 1'b0;
            end
        end
    end

    //======================================================
    // IRQ output
    //======================================================

    assign spi_irq_o =
        (irq_tx_empty & reg_tx_empty_irq_en) |
        (irq_rx_ready & reg_rx_ready_irq_en) |
        (irq_done     & reg_done_irq_en    ) |
        (irq_error    & reg_error_irq_en   );

wire gclk = clk & (reg_enable | test_enable);
logic gq;
always_ff @(posedge gclk) gq <= apb_psel;
assign dbg_o = gq;
endmodule
