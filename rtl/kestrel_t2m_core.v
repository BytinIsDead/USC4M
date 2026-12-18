// Kestrel T2M - OpenSPARC T2-inspired, mobile-tuned 64-bit CPU core (RTL prototype)
//
// Implements a subset of the T2M ISA v2.0: the SPARC V9 base integer subset
// (big-endian instructions, little-endian data, PC/nPC delay-slot pipeline,
// integer ALU/shifts/MULX, loads/stores, Bicc/CALL/JMPL, RD/WR/RDPR/WRPR no-op
// window state) plus the T2M IMPDEP1 mobile extensions (packed SIMD and CRC32C),
// WFI/hint, and 4-strand fine-grained multithreading. Each strand has its own
// 32 x 64-bit register file (flat window, CWP=0), PC, nPC, ICC and %tid.
//
// This RTL is a bare-metal execution prototype: it has no Micro-MMU, privilege
// levels, register-window rotation, traps, CAS/SWAP/LDSTUB or interrupt logic.
// Those are modeled by the full-system emulator and exercised by XNU-T2M.
// Unsupported instructions halt the strand and set halt_code.
// See docs/architecture.md for the scope and verification story.
//
// External memory model:
//   - Instruction memory: combinational read at byte address imem_addr (4-byte,
//     fetched big-endian as required by SPARC V9).
//   - Data memory: combinational read and synchronous write, 64-bit aligned word,
//     little-endian (PSTATE.CLE = 1 in the platform convention).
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
reg [63:0] npc [0:NUM_STRANDS-1];
reg [NUM_STRANDS-1:0] waiting;
reg [NUM_STRANDS-1:0] icc_n, icc_z, icc_v, icc_c;

reg [1:0]  state;
reg [1:0]  rr_ptr;
reg [1:0]  cur_strand;
reg [31:0] instr;
reg [63:0] pc_cur;
reg [63:0] npc_cur;
reg [31:0] cycle_cnt;

assign cycle_count = cycle_cnt;
assign all_idle = &waiting;

// ---------------------------------------------------------------------------
// SPARC V9 instruction fields (big-endian instruction word)
// ---------------------------------------------------------------------------
wire [1:0]  op        = instr[31:30];
wire [4:0]  rd_idx    = instr[29:25];   // destination / store data register
wire [5:0]  op3       = instr[24:19];
wire [4:0]  rs1_idx   = instr[18:14];
wire        i_bit     = instr[13];
wire        x_bit     = instr[12];
wire [12:0] imm13     = instr[12:0];
wire [63:0] imm13_s   = {{51{imm13[12]}}, imm13};
wire [4:0]  rs2_idx   = instr[4:0];
wire [7:0]  funct8    = instr[12:5];    // IMPDEP1 (i=0): bits [12:5]
wire [3:0]  br_cond   = instr[28:25];
wire        br_annul  = instr[29];
wire [21:0] br_disp22 = instr[21:0];
wire [63:0] branch_off = {{40{br_disp22[21]}}, br_disp22, 2'b00};
wire [63:0] call_off   = {{32{instr[29]}}, instr[29:0], 2'b00};

// ---------------------------------------------------------------------------
// Combinational helpers: packed SIMD, CRC32C, branch conditions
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

// SPARC V9 integer condition codes (Table 36).
function f_cond;
    input [3:0] cond;
    input n, z, v, c;
    begin
        case (cond)
            4'h0: f_cond = 1'b0; // BN: branch never
            4'h1: f_cond = z;
            4'h2: f_cond = z | (n ^ v);
            4'h3: f_cond = n ^ v;
            4'h4: f_cond = c | z;
            4'h5: f_cond = c;
            4'h6: f_cond = n;
            4'h7: f_cond = v;
            4'h8: f_cond = 1'b1;
            4'h9: f_cond = ~z;
            4'hA: f_cond = ~(z | (n ^ v));
            4'hB: f_cond = ~(n ^ v);
            4'hC: f_cond = ~(c | z);
            4'hD: f_cond = ~c;
            4'hE: f_cond = ~n;
            default: f_cond = ~v;
        endcase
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
reg [63:0] next_npc_c;
reg        cc_write_c;
reg        cc_n_c, cc_z_c, cc_v_c, cc_c_c;
reg        mem_we_c;
reg [63:0] mem_addr_c;
reg [63:0] mem_wdata_c;
reg [7:0]  mem_wstrb_c;
reg [3:0]  err_c;
reg        wait_c;

reg [63:0] a_val, b_val, d_val, alu_b, res64, ea, word_addr, shifted_rd, target;
reg [63:0] shift_cnt;
reg [64:0] sum65;
reg [32:0] sum32;
reg [2:0]  lane;
reg [31:0] t32, t32res, r32;
reg        take;
integer    k;
integer    cand;
reg        found;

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

    // Execute defaults. V9 PC/nPC update: PC <- nPC; nPC <- nPC + 4.
    wb_en_c      = 1'b0;
    wb_rd_c      = 5'd0;
    wb_data_c    = 64'd0;
    next_pc_c    = npc_cur;
    next_npc_c   = npc_cur + 64'd4;
    cc_write_c   = 1'b0;
    cc_n_c       = 1'b0;
    cc_z_c       = 1'b0;
    cc_v_c       = 1'b0;
    cc_c_c       = 1'b0;
    mem_we_c     = 1'b0;
    mem_addr_c   = 64'd0;
    mem_wdata_c  = 64'd0;
    mem_wstrb_c  = 8'd0;
    err_c        = 4'd0;
    wait_c       = 1'b0;

    a_val        = 64'd0;
    b_val        = 64'd0;
    d_val        = 64'd0;
    alu_b        = 64'd0;
    res64        = 64'd0;
    sum65        = 65'd0;
    sum32        = 33'd0;
    ea           = 64'd0;
    word_addr    = 64'd0;
    shifted_rd   = 64'd0;
    target       = 64'd0;
    shift_cnt    = 64'd0;
    lane         = 3'd0;
    t32          = 32'd0;
    t32res       = 32'd0;
    r32          = 32'd0;
    take         = 1'b0;

    if (state == S_EXEC) begin
        a_val = (rs1_idx == 5'd0) ? 64'd0 : rf[{cur_strand, rs1_idx}];
        b_val = (rs2_idx == 5'd0) ? 64'd0 : rf[{cur_strand, rs2_idx}];
        d_val = (rd_idx  == 5'd0) ? 64'd0 : rf[{cur_strand, rd_idx}];
        alu_b = i_bit ? imm13_s : b_val;

        ea         = a_val + (i_bit ? imm13_s : b_val);
        word_addr  = {ea[63:3], 3'b000};
        lane       = ea[2:0];
        shifted_rd = dmem_rdata >> (lane * 8);

        case (op)
            // ================= Format 2: SETHI / Bicc =================
            2'b00: begin
                if (instr[24:22] == 3'b100) begin
                    // SETHI: rd <- zero_extend(imm22 << 10)
                    wb_en_c   = 1'b1;
                    wb_rd_c   = rd_idx;
                    wb_data_c = {32'b0, instr[21:0], 10'b0};
                end else if (instr[24:22] == 3'b010) begin
                    // Bicc (icc): target = PC + 4*sext(disp22); delay slot at nPC
                    take = f_cond(br_cond, icc_n[cur_strand], icc_z[cur_strand],
                                  icc_v[cur_strand], icc_c[cur_strand]);
                    if (br_cond == 4'h8) begin // BA: always taken
                        if (br_annul) begin
                            next_pc_c  = pc_cur + branch_off;
                            next_npc_c = pc_cur + branch_off + 64'd4;
                        end else begin
                            next_npc_c = pc_cur + branch_off;
                        end
                    end else if (br_cond == 4'h0) begin // BN: never taken
                        if (br_annul) begin
                            next_pc_c  = pc_cur + 64'd8;
                            next_npc_c = pc_cur + 64'd12;
                        end
                    end else if (take) begin
                        // Taken conditional branch executes the delay slot even if annul=1.
                        next_npc_c = pc_cur + branch_off;
                    end else if (br_annul) begin
                        next_pc_c  = pc_cur + 64'd8;
                        next_npc_c = pc_cur + 64'd12;
                    end
                end else begin
                    err_c = 4'd1;
                end
            end

            // ================= Format 1: CALL =================
            2'b01: begin
                wb_en_c    = 1'b1;
                wb_rd_c    = 5'd15;              // %o7
                wb_data_c  = pc_cur;             // address of the CALL
                next_npc_c = pc_cur + call_off;
            end

            // ================= Format 3: ALU / system / IMPDEP1 =================
            2'b10: begin
                case (op3)
                    6'h00, 6'h10: begin // ADD / ADDCC
                        sum65     = {1'b0, a_val} + {1'b0, alu_b};
                        wb_en_c   = 1'b1;
                        wb_rd_c   = rd_idx;
                        wb_data_c = sum65[63:0];
                        if (op3 == 6'h10) begin // icc is 32-bit (N/Z/V/C from bits 31:0)
                            sum32      = {1'b0, a_val[31:0]} + {1'b0, alu_b[31:0]};
                            cc_write_c = 1'b1;
                            cc_n_c     = sum32[31];
                            cc_z_c     = (sum32[31:0] == 32'd0);
                            cc_v_c     = (a_val[31] == alu_b[31]) && (a_val[31] != sum32[31]);
                            cc_c_c     = sum32[32];
                        end
                    end
                    6'h01, 6'h11: begin // AND / ANDCC
                        res64     = a_val & alu_b;
                        wb_en_c   = 1'b1; wb_rd_c = rd_idx; wb_data_c = res64;
                        if (op3 == 6'h11) begin
                            cc_write_c = 1'b1; cc_n_c = res64[31]; cc_z_c = (res64[31:0] == 32'd0);
                        end
                    end
                    6'h02, 6'h12: begin // OR / ORCC
                        res64     = a_val | alu_b;
                        wb_en_c   = 1'b1; wb_rd_c = rd_idx; wb_data_c = res64;
                        if (op3 == 6'h12) begin
                            cc_write_c = 1'b1; cc_n_c = res64[31]; cc_z_c = (res64[31:0] == 32'd0);
                        end
                    end
                    6'h03, 6'h13: begin // XOR / XORCC
                        res64     = a_val ^ alu_b;
                        wb_en_c   = 1'b1; wb_rd_c = rd_idx; wb_data_c = res64;
                        if (op3 == 6'h13) begin
                            cc_write_c = 1'b1; cc_n_c = res64[31]; cc_z_c = (res64[31:0] == 32'd0);
                        end
                    end
                    6'h04, 6'h14: begin // SUB / SUBCC
                        res64     = a_val - alu_b;
                        wb_en_c   = 1'b1;
                        wb_rd_c   = rd_idx;
                        wb_data_c = res64;
                        if (op3 == 6'h14) begin // icc is 32-bit (N/Z/V/C from bits 31:0)
                            r32        = a_val[31:0] - alu_b[31:0];
                            cc_write_c = 1'b1;
                            cc_n_c     = r32[31];
                            cc_z_c     = (r32 == 32'd0);
                            cc_v_c     = (a_val[31] != alu_b[31]) && (a_val[31] != r32[31]);
                            cc_c_c     = (a_val[31:0] < alu_b[31:0]); // borrow
                        end
                    end
                    6'h05: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = a_val & ~alu_b; end // ANDN
                    6'h06: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = a_val | ~alu_b; end // ORN
                    6'h07: begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = ~(a_val ^ alu_b); end // XNOR
                    6'h09: begin // MULX (64-bit low product)
                        wb_en_c   = 1'b1;
                        wb_rd_c   = rd_idx;
                        wb_data_c = a_val * b_val;
                    end
                    6'h25, 6'h26, 6'h27: begin // SLL/SRL/SRA (+X)
                        if (x_bit)
                            shift_cnt = i_bit ? {58'b0, instr[5:0]} : (b_val & 64'd63);
                        else
                            shift_cnt = i_bit ? {59'b0, instr[4:0]} : (b_val & 64'd31);
                        if (!x_bit) begin
                            // 32-bit shifts operate on the low 32 bits; SLL/SRL
                            // zero-extend to 64 bits, SRA sign-extends.
                            t32 = a_val[31:0];
                            if (op3 == 6'h25)
                                t32res = t32 << shift_cnt[4:0];
                            else if (op3 == 6'h26)
                                t32res = t32 >> shift_cnt[4:0];
                            else
                                t32res = $signed(t32) >>> shift_cnt[4:0];
                            if (op3 == 6'h27)
                                wb_data_c = {{32{t32res[31]}}, t32res};
                            else
                                wb_data_c = {32'b0, t32res};
                        end else begin
                            if (op3 == 6'h25)
                                wb_data_c = a_val << shift_cnt[5:0];
                            else if (op3 == 6'h26)
                                wb_data_c = a_val >> shift_cnt[5:0];
                            else
                                wb_data_c = $signed(a_val) >>> shift_cnt[5:0];
                        end
                        wb_en_c = 1'b1;
                        wb_rd_c = rd_idx;
                    end
                    6'h28: begin // RD state register (selector in rs1 field)
                        wb_en_c = 1'b1;
                        wb_rd_c = rd_idx;
                        if (rs1_idx == 5'd19)
                            wb_data_c = {62'b0, cur_strand};       // %tid
                        else if (rs1_idx == 5'd4)
                            wb_data_c = {32'b0, cycle_cnt};        // %tick
                        else
                            wb_data_c = 64'd0;
                    end
                    6'h30: begin end // WR state register: no writable state in prototype
                    6'h2A: begin // RDPR (flat window state)
                        wb_en_c = 1'b1;
                        wb_rd_c = rd_idx;
                        if (rs1_idx == 5'd6)
                            wb_data_c = 64'h0000000000000304;      // %pstate: PRIV|TLE|CLE
                        else if (rs1_idx == 5'd10)
                            wb_data_c = 64'd6;                     // %cansave (NWINDOWS-2)
                        else if (rs1_idx == 5'd31)
                            wb_data_c = 64'h0000000100000207;      // %ver: impl 1, maxtl 2, maxwin 7
                        else
                            wb_data_c = 64'd0;
                    end
                    6'h32: begin end // WRPR: pstate/cwp model is fixed in this prototype
                    6'h38: begin // JMPL
                        wb_en_c    = 1'b1;
                        wb_rd_c    = rd_idx;
                        wb_data_c  = pc_cur;
                        next_npc_c = ea;
                    end
                    6'h36: begin // IMPDEP1: T2M mobile extensions
                        if (i_bit) begin
                            if (imm13 == 13'h100) begin
                                wait_c = 1'b1;                 // WFI
                            end else if (imm13 == 13'h110 || imm13 == 13'h111 ||
                                         imm13 == 13'h112) begin
                                // hint n: no architectural effect in RTL
                            end else begin
                                err_c = 4'd1;
                            end
                        end else begin
                            wb_en_c = 1'b1;
                            wb_rd_c = rd_idx;
                            case (funct8)
                                8'h00: wb_data_c = f_vadd_b8(a_val, b_val);
                                8'h01: wb_data_c = f_vsub_b8(a_val, b_val);
                                8'h02: wb_data_c = f_vmul_b8(a_val, b_val);
                                8'h03: wb_data_c = f_vmax_u8(a_val, b_val);
                                8'h04: wb_data_c = f_vmin_u8(a_val, b_val);
                                8'h05: wb_data_c = f_vadd_h4(a_val, b_val);
                                8'h06: wb_data_c = f_vsub_h4(a_val, b_val);
                                8'h07: wb_data_c = f_vadd_w2(a_val, b_val);
                                8'h08: wb_data_c = f_vsub_w2(a_val, b_val);
                                8'h09: wb_data_c = {32'b0, f_crc32c_byte(a_val[31:0], b_val[7:0])};
                                8'h0A: wb_data_c = {32'b0, f_crc32c_word(a_val[31:0], b_val[31:0])};
                                default: begin wb_en_c = 1'b0; err_c = 4'd1; end
                            endcase
                        end
                    end
                    default: err_c = 4'd1;
                endcase
            end

            // ================= Format 3: Loads / Stores =================
            default: begin
                case (op3)
                    6'h00: begin // LDUW
                        mem_addr_c = word_addr;
                        if (lane[1:0] != 2'b00) err_c = 4'd2;
                        else begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = {32'b0, shifted_rd[31:0]}; end
                    end
                    6'h01: begin // LDUB
                        mem_addr_c = word_addr;
                        wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = {56'b0, shifted_rd[7:0]};
                    end
                    6'h02: begin // LDUH
                        mem_addr_c = word_addr;
                        if (lane[0] != 1'b0) err_c = 4'd2;
                        else begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = {48'b0, shifted_rd[15:0]}; end
                    end
                    6'h08: begin // LDSW
                        mem_addr_c = word_addr;
                        if (lane[1:0] != 2'b00) err_c = 4'd2;
                        else begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = {{32{shifted_rd[31]}}, shifted_rd[31:0]}; end
                    end
                    6'h09: begin // LDSB
                        mem_addr_c = word_addr;
                        wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = {{56{shifted_rd[7]}}, shifted_rd[7:0]};
                    end
                    6'h0A: begin // LDSH
                        mem_addr_c = word_addr;
                        if (lane[0] != 1'b0) err_c = 4'd2;
                        else begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = {{48{shifted_rd[15]}}, shifted_rd[15:0]}; end
                    end
                    6'h0B: begin // LDX
                        mem_addr_c = word_addr;
                        if (lane != 3'd0) err_c = 4'd2;
                        else begin wb_en_c = 1'b1; wb_rd_c = rd_idx; wb_data_c = dmem_rdata; end
                    end
                    6'h04: begin // STW
                        mem_addr_c = word_addr;
                        if (lane[1:0] != 2'b00) err_c = 4'd2;
                        else begin
                            mem_we_c    = 1'b1;
                            mem_wstrb_c = 8'h0F << lane;
                            mem_wdata_c = d_val << (lane * 8);
                        end
                    end
                    6'h05: begin // STB
                        mem_addr_c = word_addr;
                        mem_we_c    = 1'b1;
                        mem_wstrb_c = 8'h01 << lane;
                        mem_wdata_c = d_val << (lane * 8);
                    end
                    6'h06: begin // STH
                        mem_addr_c = word_addr;
                        if (lane[0] != 1'b0) err_c = 4'd2;
                        else begin
                            mem_we_c    = 1'b1;
                            mem_wstrb_c = 8'h03 << lane;
                            mem_wdata_c = d_val << (lane * 8);
                        end
                    end
                    6'h0E: begin // STX
                        mem_addr_c = word_addr;
                        if (lane != 3'd0) err_c = 4'd2;
                        else begin
                            mem_we_c    = 1'b1;
                            mem_wstrb_c = 8'hFF;
                            mem_wdata_c = d_val;
                        end
                    end
                    default: err_c = 4'd1;
                endcase
            end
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
        npc_cur     <= 64'd4;
        cycle_cnt   <= 32'd0;
        halt_code   <= 4'd0;
        waiting     <= {NUM_STRANDS{1'b0}};
        icc_n       <= {NUM_STRANDS{1'b0}};
        icc_z       <= {NUM_STRANDS{1'b0}};
        icc_v       <= {NUM_STRANDS{1'b0}};
        icc_c       <= {NUM_STRANDS{1'b0}};
        for (i = 0; i < NUM_STRANDS; i = i + 1) begin
            pc[i]  <= 64'd0;
            npc[i] <= 64'd4;
        end
        for (i = 0; i < RF_DEPTH; i = i + 1) rf[i] <= 64'd0;
    end else begin
        cycle_cnt <= cycle_cnt + 32'd1;
        case (state)
            S_FETCH: begin
                if (sel_valid_c) begin
                    cur_strand <= sel_strand_c;
                    pc_cur     <= pc[sel_strand_c];
                    npc_cur    <= npc[sel_strand_c];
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
                    pc[cur_strand]  <= next_pc_c;
                    npc[cur_strand] <= next_npc_c;
                    if (cc_write_c) begin
                        icc_n[cur_strand] <= cc_n_c;
                        icc_z[cur_strand] <= cc_z_c;
                        icc_v[cur_strand] <= cc_v_c;
                        icc_c[cur_strand] <= cc_c_c;
                    end
                    if (wait_c)
                        waiting[cur_strand] <= 1'b1;
                    rr_ptr <= (cur_strand == LAST_STRAND) ? 2'd0 : cur_strand + 2'd1;
                    state  <= S_FETCH;
                end
            end
            default: state <= S_FETCH;
        endcase
    end
end

endmodule
