// Kestrel T2M - OpenSPARC T2-inspired, mobile-tuned 64-bit CPU core (RTL prototype)
//
// Implements the T2M ISA v1.0 base integer subset, packed SIMD, CRC32C, LR/SC,
// WFI/hint, and 4-strand fine-grained multithreading. Each strand has its own
// 32 x 64-bit register file, PC, architecture state, and LR/SC reservation.
//
// This RTL is a bare-metal execution prototype: it has no Micro-MMU, privilege
// levels, or trap vector. Those are modeled by the full-system emulator and
// exercised by XNU-T2M. Unsupported system operations halt the strand and set
// halt_code. See docs/architecture.md for the scope and verification story.
//
// External memory model:
//   - Instruction memory: combinational read at byte address imem_addr (4-byte).
//   - Data memory: combinational read and synchronous write, 64-bit aligned word.
//     dmem_wdata is lane-positioned; dmem_wstrb selects bytes.
//
`timescale 1ns/1ps

module kestrel_t2m_core #(
    parameter integer NUM_STRANDS = 4,
    parameter integer CORE_ID = 0
) (
    input  wire        clk,
    input  wire        rst_n,

    output wire [63:0] imem_addr,
    input  wire [31:0] imem_rdata,

    output wire        dmem_we,
    output wire [63:0] dmem_addr,
    output wire [63:0] dmem_wdata,
    output wire [7:0]  dmem_wstrb,
    input  wire [63:0] dmem_rdata,

    output wire [31:0] cycle_count,
    output reg  [3:0]  halt_code,
    output wire        all_idle
);

localparam integer RF_DEPTH = NUM_STRANDS * 32;
localparam [1:0] S_FETCH = 2'd0;
localparam [1:0] S_EXEC  = 2'd1;
localparam [1:0] LAST_STRAND = NUM_STRANDS - 1;

// ---------------------------------------------------------------------------
// Architectural state
// ---------------------------------------------------------------------------
reg [63:0] rf [0:RF_DEPTH-1];
reg [63:0] pc [0:NUM_STRANDS-1];
reg [NUM_STRANDS-1:0] waiting;
reg [NUM_STRANDS-1:0] resv_valid;
reg [60:0] resv_word [0:NUM_STRANDS-1];

reg [1:0]  state;
reg [1:0]  rr_ptr;
reg [1:0]  cur_strand;
reg [31:0] instr;
reg [63:0] pc_cur;
reg [31:0] cycle_cnt;

assign cycle_count = cycle_cnt;
assign all_idle = &waiting;

// ---------------------------------------------------------------------------
// Instruction fields
// ---------------------------------------------------------------------------
wire [7:0]  op        = instr[31:24];
wire [4:0]  rd_idx    = instr[23:19];
wire [4:0]  rs1_idx   = instr[18:14];
wire [4:0]  rs2_idx   = instr[13:9];
wire [13:0] imm14     = instr[13:0];
wire [63:0] imm14_s   = {{50{imm14[13]}}, imm14};
wire [63:0] imm14_u   = {50'b0, imm14};
wire [4:0]  br_rs1    = instr[19:15];
wire [4:0]  br_rs2    = instr[14:10];
wire [9:0]  br_imm10  = instr[9:0];
wire [3:0]  br_cond   = instr[23:20];
wire [18:0] imm19     = instr[18:0];

// ---------------------------------------------------------------------------
// Combinational helpers: packed SIMD and CRC32C
// ---------------------------------------------------------------------------
function [63:0] f_vadd_b8;
    input [63:0] a, b;
    integer i;
    begin
        for (i = 0; i < 8; i = i + 1)
            f_vadd_b8[i*8 +: 8] = a[i*8 +: 8] + b[i*8 +: 8];
    end
endfunction

function [63:0] f_vsub_b8;
    input [63:0] a, b;
    integer i;
    begin
        for (i = 0; i < 8; i = i + 1)
            f_vsub_b8[i*8 +: 8] = a[i*8 +: 8] - b[i*8 +: 8];
    end
endfunction

function [63:0] f_vmul_b8;
    input [63:0] a, b;
    integer i;
    reg [15:0] p;
    begin
        for (i = 0; i < 8; i = i + 1) begin
            p = a[i*8 +: 8] * b[i*8 +: 8];
            f_vmul_b8[i*8 +: 8] = p[7:0];
        end
    end
endfunction

function [63:0] f_vmax_u8;
    input [63:0] a, b;
    integer i;
    begin
        for (i = 0; i < 8; i = i + 1)
            f_vmax_u8[i*8 +: 8] = (a[i*8 +: 8] >= b[i*8 +: 8]) ? a[i*8 +: 8] : b[i*8 +: 8];
    end
endfunction

function [63:0] f_vmin_u8;
    input [63:0] a, b;
    integer i;
    begin
        for (i = 0; i < 8; i = i + 1)
            f_vmin_u8[i*8 +: 8] = (a[i*8 +: 8] <= b[i*8 +: 8]) ? a[i*8 +: 8] : b[i*8 +: 8];
    end
endfunction

function [63:0] f_vadd_h4;
    input [63:0] a, b;
    integer i;
    begin
        for (i = 0; i < 4; i = i + 1)
            f_vadd_h4[i*16 +: 16] = a[i*16 +: 16] + b[i*16 +: 16];
    end
endfunction

function [63:0] f_vsub_h4;
    input [63:0] a, b;
    integer i;
    begin
        for (i = 0; i < 4; i = i + 1)
            f_vsub_h4[i*16 +: 16] = a[i*16 +: 16] - b[i*16 +: 16];
    end
endfunction

function [63:0] f_vadd_w2;
    input [63:0] a, b;
    begin
        f_vadd_w2[31:0]  = a[31:0]  + b[31:0];
        f_vadd_w2[63:32] = a[63:32] + b[63:32];
    end
endfunction

function [63:0] f_vsub_w2;
    input [63:0] a, b;
    begin
        f_vsub_w2[31:0]  = a[31:0]  - b[31:0];
        f_vsub_w2[63:32] = a[63:32] - b[63:32];
    end
endfunction

function [31:0] f_crc32c_byte;
    input [31:0] crc;
    input [7:0]  data;
    integer i;
    reg [31:0] c;
    begin
        c = crc ^ {24'b0, data};
        for (i = 0; i < 8; i = i + 1)
            c = (c >> 1) ^ (c[0] ? 32'h82F63B78 : 32'h00000000);
        f_crc32c_byte = c;
    end
endfunction

function [31:0] f_crc32c_word;
    input [31:0] crc;
    input [31:0] data;
    reg [31:0] c;
    begin
        c = f_crc32c_byte(crc, data[7:0]);
        c = f_crc32c_byte(c, data[15:8]);
        c = f_crc32c_byte(c, data[23:16]);
        c = f_crc32c_byte(c, data[31:24]);
        f_crc32c_word = c;
    end
endfunction

// ---------------------------------------------------------------------------
// Combinational control
// ---------------------------------------------------------------------------
reg [63:0] imem_addr_c;
reg        sel_valid_c;
reg [1:0]  sel_strand_c;

reg        wb_en_c;
reg [4:0]  wb_rd_c;
reg [63:0] wb_data_c;
reg [63:0] next_pc_c;
reg        mem_we_c;
reg [63:0] mem_addr_c;
reg [63:0] mem_wdata_c;
reg [7:0]  mem_wstrb_c;
reg [3:0]  err_c;
reg        wait_c;
reg        resv_set_c;
reg        resv_clr_c;
reg [60:0] resv_word_c;

reg [63:0] rs1_val, rs2_val, rd_val, br1_val, br2_val;
reg [63:0] ea, word_addr, shifted_rd;
reg [63:0] branch_off, jal_off;
reg [3:0]  lane;
reg        take;
reg        sc_ok;
reg        found;
integer    k;
integer    cand;
integer    lane_shift;

always @* begin
    // Fetch selection
    imem_addr_c   = 64'd0;
    sel_valid_c   = 1'b0;
    sel_strand_c  = 2'd0;
    found         = 1'b0;
    if (state == S_FETCH) begin
        for (k = 0; k < NUM_STRANDS; k = k + 1) begin
            cand = (rr_ptr + k) % NUM_STRANDS;
            if (!found && !waiting[cand]) begin
                found = 1'b1;
                sel_strand_c = cand[1:0];
            end
        end
        if (found) begin
            sel_valid_c = 1'b1;
            imem_addr_c = pc[sel_strand_c];
        end
    end

    // Execute defaults
    wb_en_c      = 1'b0;
    wb_rd_c      = 5'd0;
    wb_data_c    = 64'd0;
    next_pc_c    = pc_cur + 64'd4;
    mem_we_c     = 1'b0;
    mem_addr_c   = 64'd0;
    mem_wdata_c  = 64'd0;
    mem_wstrb_c  = 8'd0;
    err_c        = 4'd0;
    wait_c       = 1'b0;
    resv_set_c   = 1'b0;
    resv_clr_c   = 1'b0;
    resv_word_c  = 61'd0;

    rs1_val      = 64'd0;
    rs2_val      = 64'd0;
    rd_val       = 64'd0;
    br1_val      = 64'd0;
    br2_val      = 64'd0;
    ea           = 64'd0;
    word_addr    = 64'd0;
    shifted_rd   = 64'd0;
    branch_off   = {{52{br_imm10[9]}}, br_imm10, 2'b00};
    jal_off      = {{43{imm19[18]}}, imm19, 2'b00};
    lane         = 4'd0;
    take         = 1'b0;
    sc_ok        = 1'b0;
    lane_shift   = 0;

    if (state == S_EXEC) begin
        rs1_val = (rs1_idx == 5'd0) ? 64'd0 : rf[{cur_strand, rs1_idx}];
        rs2_val = (rs2_idx == 5'd0) ? 64'd0 : rf[{cur_strand, rs2_idx}];
        rd_val  = (rd_idx  == 5'd0) ? 64'd0 : rf[{cur_strand, rd_idx}];
        br1_val = (br_rs1  == 5'd0) ? 64'd0 : rf[{cur_strand, br_rs1}];
        br2_val = (br_rs2  == 5'd0) ? 64'd0 : rf[{cur_strand, br_rs2}];

        ea        = rs1_val + imm14_s;
        word_addr = {ea[63:3], 3'b000};
        lane      = {1'b0, ea[2:0]};
        lane_shift = ea[2:0] * 8;
        shifted_rd = dmem_rdata >> lane_shift;

        case (op)
            // ---------------- Upper address ----------------
            8'h00: begin // SETHI
                wb_en_c   = 1'b1;
                wb_rd_c   = rd_idx;
                wb_data_c = {{32{imm19[18]}}, imm19, 13'b0};
            end

            // ---------------- Integer register-register ----------------
            8'h01: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val + rs2_val; end
            8'h02: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val - rs2_val; end
            8'h03: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val & rs2_val; end
            8'h04: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val | rs2_val; end
            8'h05: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val ^ rs2_val; end
            8'h06: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val << rs2_val[5:0]; end
            8'h07: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val >> rs2_val[5:0]; end
            8'h08: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = $signed(rs1_val) >>> rs2_val[5:0]; end
            8'h09: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = ($signed(rs1_val) < $signed(rs2_val)) ? 64'd1 : 64'd0; end
            8'h0A: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = (rs1_val < rs2_val) ? 64'd1 : 64'd0; end
            8'h0B: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val * rs2_val; end

            // ---------------- Integer register-immediate ----------------
            8'h10: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val + imm14_s; end
            8'h11: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val & imm14_u; end
            8'h12: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val | imm14_u; end
            8'h13: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val ^ imm14_u; end
            8'h14: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = ($signed(rs1_val) < $signed(imm14_s)) ? 64'd1 : 64'd0; end
            8'h15: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = (rs1_val < imm14_s) ? 64'd1 : 64'd0; end
            8'h16: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val << imm14[5:0]; end
            8'h17: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = rs1_val >> imm14[5:0]; end
            8'h18: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = $signed(rs1_val) >>> imm14[5:0]; end

            // ---------------- Loads ----------------
            8'h20: begin // LB
                mem_addr_c = word_addr;
                wb_en_c = 1'b1; wb_rd_c = rd_idx;
                wb_data_c = {{56{shifted_rd[7]}}, shifted_rd[7:0]};
            end
            8'h21: begin // LBU
                mem_addr_c = word_addr;
                wb_en_c = 1'b1; wb_rd_c = rd_idx;
                wb_data_c = {56'b0, shifted_rd[7:0]};
            end
            8'h22: begin // LH
                mem_addr_c = word_addr;
                if (lane[0] != 1'b0) err_c = 4'd2;
                else begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = {{48{shifted_rd[15]}}, shifted_rd[15:0]}; end
            end
            8'h23: begin // LHU
                mem_addr_c = word_addr;
                if (lane[0] != 1'b0) err_c = 4'd2;
                else begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = {48'b0, shifted_rd[15:0]}; end
            end
            8'h24: begin // LW
                mem_addr_c = word_addr;
                if (lane[1:0] != 2'b00) err_c = 4'd2;
                else begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = {{32{shifted_rd[31]}}, shifted_rd[31:0]}; end
            end
            8'h25: begin // LWU
                mem_addr_c = word_addr;
                if (lane[1:0] != 2'b00) err_c = 4'd2;
                else begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = {32'b0, shifted_rd[31:0]}; end
            end
            8'h26: begin // LD
                mem_addr_c = word_addr;
                if (lane != 4'd0) err_c = 4'd2;
                else begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = dmem_rdata; end
            end

            // ---------------- LR.D / SC.D / FENCE ----------------
            8'h27: begin // LR.D
                word_addr  = {ea[63:3], 3'b000};
                mem_addr_c = word_addr;
                if (lane != 4'd0) err_c = 4'd2;
                else begin
                    wb_en_c     = 1'b1;
                    wb_rd_c     = rd_idx;
                    wb_data_c   = dmem_rdata;
                    resv_set_c  = 1'b1;
                    resv_word_c = word_addr[63:3];
                end
            end
            8'h28: begin // SC.D
                word_addr  = {ea[63:3], 3'b000};
                mem_addr_c = word_addr;
                if (lane != 4'd0) err_c = 4'd2;
                else begin
                    sc_ok       = resv_valid[cur_strand] && (resv_word[cur_strand] == word_addr[63:3]);
                    resv_clr_c  = 1'b1;
                    wb_en_c     = 1'b1;
                    wb_rd_c     = rd_idx;
                    wb_data_c   = sc_ok ? 64'd1 : 64'd0;
                    if (sc_ok) begin
                        mem_we_c    = 1'b1;
                        mem_wstrb_c = 8'hFF;
                        mem_wdata_c = rs2_val;
                    end
                end
            end
            8'h29: begin end // FENCE: sequential machine, no operation

            // ---------------- Stores (S-type: data in rd field) ----------------
            8'h30: begin // SB
                mem_addr_c = word_addr;
                mem_we_c = 1'b1;
                mem_wstrb_c = 8'h01 << lane[2:0];
                mem_wdata_c = rd_val << lane_shift;
            end
            8'h31: begin // SH
                mem_addr_c = word_addr;
                if (lane[0] != 1'b0) err_c = 4'd2;
                else begin
                    mem_we_c = 1'b1;
                    mem_wstrb_c = 8'h03 << lane[2:0];
                    mem_wdata_c = rd_val << lane_shift;
                end
            end
            8'h32: begin // SW
                mem_addr_c = word_addr;
                if (lane[1:0] != 2'b00) err_c = 4'd2;
                else begin
                    mem_we_c = 1'b1;
                    mem_wstrb_c = 8'h0F << lane[2:0];
                    mem_wdata_c = rd_val << lane_shift;
                end
            end
            8'h33: begin // SD
                mem_addr_c = word_addr;
                if (lane != 4'd0) err_c = 4'd2;
                else begin
                    mem_we_c = 1'b1;
                    mem_wstrb_c = 8'hFF;
                    mem_wdata_c = rd_val;
                end
            end

            // ---------------- Branches ----------------
            8'h40: begin
                case (br_cond)
                    4'h0: take = (br1_val == br2_val);
                    4'h1: take = (br1_val != br2_val);
                    4'h2: take = ($signed(br1_val) <  $signed(br2_val));
                    4'h3: take = ($signed(br1_val) >= $signed(br2_val));
                    4'h4: take = (br1_val <  br2_val);
                    4'h5: take = (br1_val >= br2_val);
                    4'h6: take = ($signed(br1_val) >  $signed(br2_val));
                    4'h7: take = ($signed(br1_val) <= $signed(br2_val));
                    4'h8: take = (br1_val >  br2_val);
                    4'h9: take = (br1_val <= br2_val);
                    4'hA: take = 1'b1;
                    default: begin take = 1'b0; err_c = 4'd1; end
                endcase
                if (take) next_pc_c = pc_cur + branch_off;
            end
            8'h41: begin // JAL
                wb_en_c   = 1'b1;
                wb_rd_c   = rd_idx;
                wb_data_c = pc_cur + 64'd4;
                next_pc_c = pc_cur + jal_off;
            end
            8'h42: begin // JALR
                wb_en_c   = 1'b1;
                wb_rd_c   = rd_idx;
                wb_data_c = pc_cur + 64'd4;
                next_pc_c = (rs1_val + imm14_s) & ~64'd1;
            end

            // ---------------- System / power ----------------
            8'h50: begin // RDASR
                wb_en_c = 1'b1;
                wb_rd_c = rd_idx;
                if (imm14 == 14'd0)
                    wb_data_c = {48'b0, (CORE_ID & 8'hFF), 6'b0, cur_strand};
                else if (imm14 == 14'd7)
                    wb_data_c = {32'b0, cycle_cnt};
                else
                    wb_data_c = 64'd0;
            end
            8'h51: begin end // WRASR: no persistent writable ASRs in RTL prototype
            8'h52: begin err_c = 4'd3; end // TRAP: not implemented in RTL prototype
            8'h53: begin err_c = 4'd4; end // SRET: not implemented in RTL prototype
            8'h54: begin wait_c = 1'b1; end // WFI
            8'h55: begin end // HINT: scheduling hint, no architectural effect

            // ---------------- Mobile SIMD and CRC32C ----------------
            8'h60: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = f_vadd_b8(rs1_val, rs2_val); end
            8'h61: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = f_vsub_b8(rs1_val, rs2_val); end
            8'h62: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = f_vmul_b8(rs1_val, rs2_val); end
            8'h63: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = f_vmax_u8(rs1_val, rs2_val); end
            8'h64: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = f_vmin_u8(rs1_val, rs2_val); end
            8'h65: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = f_vadd_h4(rs1_val, rs2_val); end
            8'h66: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = f_vsub_h4(rs1_val, rs2_val); end
            8'h67: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = f_vadd_w2(rs1_val, rs2_val); end
            8'h68: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = f_vsub_w2(rs1_val, rs2_val); end
            8'h69: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = {32'b0, f_crc32c_byte(rs1_val[31:0], rs2_val[7:0])}; end
            8'h6A: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = {32'b0, f_crc32c_word(rs1_val[31:0], rs2_val[31:0])}; end

            default: begin err_c = 4'd1; end
        endcase
    end
end

assign imem_addr  = imem_addr_c;
assign dmem_we    = mem_we_c;
assign dmem_addr  = mem_addr_c;
assign dmem_wdata = mem_wdata_c;
assign dmem_wstrb = mem_wstrb_c;

// ---------------------------------------------------------------------------
// Sequential state update
// ---------------------------------------------------------------------------
integer i;
always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        state       <= S_FETCH;
        rr_ptr      <= 2'd0;
        cur_strand  <= 2'd0;
        instr       <= 32'd0;
        pc_cur      <= 64'd0;
        cycle_cnt   <= 32'd0;
        halt_code   <= 4'd0;
        waiting     <= {NUM_STRANDS{1'b0}};
        resv_valid  <= {NUM_STRANDS{1'b0}};
        for (i = 0; i < NUM_STRANDS; i = i + 1) begin
            pc[i]        <= 64'd0;
            resv_word[i] <= 61'd0;
        end
        for (i = 0; i < RF_DEPTH; i = i + 1) rf[i] <= 64'd0;
    end else begin
        cycle_cnt <= cycle_cnt + 32'd1;
        case (state)
            S_FETCH: begin
                if (sel_valid_c) begin
                    cur_strand <= sel_strand_c;
                    pc_cur     <= pc[sel_strand_c];
                    instr      <= imem_rdata;
                    state      <= S_EXEC;
                end
            end
            S_EXEC: begin
                if (err_c != 4'd0) begin
                    if (halt_code == 4'd0) halt_code <= err_c;
                    waiting[cur_strand] <= 1'b1;
                    rr_ptr <= (cur_strand == LAST_STRAND) ? 2'd0 : cur_strand + 2'd1;
                    state  <= S_FETCH;
                end else begin
                    if (wb_en_c && (wb_rd_c != 5'd0))
                        rf[{cur_strand, wb_rd_c}] <= wb_data_c;
                    pc[cur_strand] <= next_pc_c;
                    if (wait_c)
                        waiting[cur_strand] <= 1'b1;
                    if (resv_clr_c)
                        resv_valid[cur_strand] <= 1'b0;
                    if (resv_set_c) begin
                        resv_valid[cur_strand] <= 1'b1;
                        resv_word[cur_strand]  <= resv_word_c;
                    end
                    rr_ptr <= (cur_strand == LAST_STRAND) ? 2'd0 : cur_strand + 2'd1;
                    state  <= S_FETCH;
                end
            end
            default: state <= S_FETCH;
        endcase
    end
end

endmodule
