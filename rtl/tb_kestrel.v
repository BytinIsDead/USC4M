// Testbench for the Kestrel T2M RTL prototype.
// Loads a byte-per-line hex image (t2asm --hexbytes) into 64 KiB of RAM, runs
// the 4-strand core, and watches the Thingmabob finisher address 0x1000FF00.
`timescale 1ns/1ps

module tb_kestrel;
    localparam integer MEM_BYTES = 65536;
    localparam [63:0] FINISHER_ADDR = 64'h000000001000FF00;
    localparam integer RESULTS_BASE = 16'h4100;
    localparam integer VEC_RESULTS  = 16'h4120;
    localparam integer DONE_FLAGS   = 16'h4140;

    reg clk = 1'b0;
    reg rst_n = 1'b0;

    wire [63:0] imem_addr;
    wire [31:0] imem_rdata;
    wire        dmem_we;
    wire [63:0] dmem_addr;
    wire [63:0] dmem_wdata;
    wire [7:0]  dmem_wstrb;
    wire [63:0] dmem_rdata;
    wire [31:0] cycle_count;
    wire [3:0]  halt_code;
    wire        all_idle;

    reg [7:0] mem [0:MEM_BYTES-1];

    reg        done = 1'b0;
    reg [7:0]  finish_code = 8'h00;
    reg [1023:0] hexfile;
    integer    fd, code, b, addr, i, bi;

    kestrel_t2m_core #(
        .NUM_STRANDS(4),
        .CORE_ID(0)
    ) dut (
        .clk(clk),
        .rst_n(rst_n),
        .imem_addr(imem_addr),
        .imem_rdata(imem_rdata),
        .dmem_we(dmem_we),
        .dmem_addr(dmem_addr),
        .dmem_wdata(dmem_wdata),
        .dmem_wstrb(dmem_wstrb),
        .dmem_rdata(dmem_rdata),
        .cycle_count(cycle_count),
        .halt_code(halt_code),
        .all_idle(all_idle)
    );

    always #5 clk = ~clk;

    // Combinational instruction memory read (big-endian SPARC V9 instruction word).
    assign imem_rdata = (imem_addr <= (MEM_BYTES - 4))
        ? {mem[imem_addr], mem[imem_addr + 1], mem[imem_addr + 2], mem[imem_addr + 3]}
        : 32'h00000000;

    // Combinational data memory read (64-bit aligned word, little-endian).
    assign dmem_rdata = (dmem_addr <= (MEM_BYTES - 8))
        ? {mem[dmem_addr + 7], mem[dmem_addr + 6], mem[dmem_addr + 5], mem[dmem_addr + 4],
           mem[dmem_addr + 3], mem[dmem_addr + 2], mem[dmem_addr + 1], mem[dmem_addr]}
        : 64'h0000000000000000;

    // Synchronous data memory write with byte enables; finisher ends the test.
    always @(posedge clk) begin
        if (rst_n && dmem_we) begin
            if (dmem_addr == FINISHER_ADDR) begin
                done        <= 1'b1;
                finish_code <= dmem_wdata[7:0];
            end else if (dmem_addr <= (MEM_BYTES - 8)) begin
                for (bi = 0; bi < 8; bi = bi + 1)
                    if (dmem_wstrb[bi])
                        mem[dmem_addr + bi] <= dmem_wdata[bi*8 +: 8];
            end
        end
    end

    initial begin
        for (i = 0; i < MEM_BYTES; i = i + 1) mem[i] = 8'h00;
        if (!$value$plusargs("HEX=%s", hexfile)) hexfile = "build/rtl_test.hex";
        fd = $fopen(hexfile, "r");
        if (fd == 0) begin
            $display("FAIL: cannot open hex image %0s", hexfile);
            $finish;
        end
        addr = 0;
        while (!$feof(fd)) begin
            code = $fscanf(fd, "%h", b);
            if (code == 1) begin
                if (addr < MEM_BYTES) mem[addr] = b[7:0];
                addr = addr + 1;
            end
        end
        $fclose(fd);
        rst_n = 1'b0;
        #20;
        rst_n = 1'b1;
    end

    initial begin
        #5000000;
        $display("FAIL: timeout after %0d cycles (done=%0d halt=%0d all_idle=%0d)", cycle_count, done, halt_code, all_idle);
        $finish;
    end

    initial begin
        wait (done || (halt_code != 4'd0));
        #2;
        if (halt_code != 4'd0) begin
            $display("FAIL: Kestrel T2M RTL halted, halt_code=%0d at cycle %0d", halt_code, cycle_count);
        end else if (finish_code == 8'h00) begin
            $display("PASS: Kestrel T2M RTL test passed at cycle %0d", cycle_count);
            $display("  strand sums : %016h %016h %016h %016h",
                     {mem[RESULTS_BASE+7], mem[RESULTS_BASE+6], mem[RESULTS_BASE+5], mem[RESULTS_BASE+4],
                      mem[RESULTS_BASE+3], mem[RESULTS_BASE+2], mem[RESULTS_BASE+1], mem[RESULTS_BASE+0]},
                     {mem[RESULTS_BASE+15], mem[RESULTS_BASE+14], mem[RESULTS_BASE+13], mem[RESULTS_BASE+12],
                      mem[RESULTS_BASE+11], mem[RESULTS_BASE+10], mem[RESULTS_BASE+9], mem[RESULTS_BASE+8]},
                     {mem[RESULTS_BASE+23], mem[RESULTS_BASE+22], mem[RESULTS_BASE+21], mem[RESULTS_BASE+20],
                      mem[RESULTS_BASE+19], mem[RESULTS_BASE+18], mem[RESULTS_BASE+17], mem[RESULTS_BASE+16]},
                     {mem[RESULTS_BASE+31], mem[RESULTS_BASE+30], mem[RESULTS_BASE+29], mem[RESULTS_BASE+28],
                      mem[RESULTS_BASE+27], mem[RESULTS_BASE+26], mem[RESULTS_BASE+25], mem[RESULTS_BASE+24]});
            $display("  vadd.b8     : %016h %016h %016h %016h",
                     {mem[VEC_RESULTS+7], mem[VEC_RESULTS+6], mem[VEC_RESULTS+5], mem[VEC_RESULTS+4],
                      mem[VEC_RESULTS+3], mem[VEC_RESULTS+2], mem[VEC_RESULTS+1], mem[VEC_RESULTS+0]},
                     {mem[VEC_RESULTS+15], mem[VEC_RESULTS+14], mem[VEC_RESULTS+13], mem[VEC_RESULTS+12],
                      mem[VEC_RESULTS+11], mem[VEC_RESULTS+10], mem[VEC_RESULTS+9], mem[VEC_RESULTS+8]},
                     {mem[VEC_RESULTS+23], mem[VEC_RESULTS+22], mem[VEC_RESULTS+21], mem[VEC_RESULTS+20],
                      mem[VEC_RESULTS+19], mem[VEC_RESULTS+18], mem[VEC_RESULTS+17], mem[VEC_RESULTS+16]},
                     {mem[VEC_RESULTS+31], mem[VEC_RESULTS+30], mem[VEC_RESULTS+29], mem[VEC_RESULTS+28],
                      mem[VEC_RESULTS+27], mem[VEC_RESULTS+26], mem[VEC_RESULTS+25], mem[VEC_RESULTS+24]});
            $display("  done flags  : %0d %0d %0d %0d",
                     {mem[DONE_FLAGS+7], mem[DONE_FLAGS+6], mem[DONE_FLAGS+5], mem[DONE_FLAGS+4],
                      mem[DONE_FLAGS+3], mem[DONE_FLAGS+2], mem[DONE_FLAGS+1], mem[DONE_FLAGS+0]},
                     {mem[DONE_FLAGS+15], mem[DONE_FLAGS+14], mem[DONE_FLAGS+13], mem[DONE_FLAGS+12],
                      mem[DONE_FLAGS+11], mem[DONE_FLAGS+10], mem[DONE_FLAGS+9], mem[DONE_FLAGS+8]},
                     {mem[DONE_FLAGS+23], mem[DONE_FLAGS+22], mem[DONE_FLAGS+21], mem[DONE_FLAGS+20],
                      mem[DONE_FLAGS+19], mem[DONE_FLAGS+18], mem[DONE_FLAGS+17], mem[DONE_FLAGS+16]},
                     {mem[DONE_FLAGS+31], mem[DONE_FLAGS+30], mem[DONE_FLAGS+29], mem[DONE_FLAGS+28],
                      mem[DONE_FLAGS+27], mem[DONE_FLAGS+26], mem[DONE_FLAGS+25], mem[DONE_FLAGS+24]});
        end else begin
            $display("FAIL: Kestrel T2M RTL test finisher code 0x%02h at cycle %0d", finish_code, cycle_count);
        end
        $finish;
    end
endmodule
