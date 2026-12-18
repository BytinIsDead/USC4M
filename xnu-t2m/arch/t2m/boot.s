# XNU-T2M architecture boot for Kestrel T2M (T2M ISA v2.0, SPARC V9 base).
# Address 0 is the reset vector for every hardware strand.
# Strand 0 boots the kernel; the other strands park in WFI.

_start:
    rd %tid, %g1
    tst %g1
    bnz secondary_park
    nop

    # Reset PSTATE is supervisor with big-endian data; switch to little-endian
    # data (CLE=1) and trap little-endian (TLE=1) for the kernel.
    wrpr %g0, 0x304, %pstate
    set BOOT_STACK_TOP, %sp

    # Build the 32 KiB V9 trap table at TRAP_TABLE: 1024 entries (two 512-entry
    # tables for TL=0 and TL>0), each holding an 8-instruction copy of the stub.
    set TRAP_TABLE, %o1
    set trap_stub_template, %o2
    mov 1024, %o3
copy_trap_table:
    ldx [%o2 + 0], %g2
    ldx [%o2 + 8], %g3
    ldx [%o2 + 16], %g4
    ldx [%o2 + 24], %g5
    stx %g2, [%o1 + 0]
    stx %g3, [%o1 + 8]
    stx %g4, [%o1 + 16]
    stx %g5, [%o1 + 24]
    add %o1, 32, %o1
    dec %o3
    tst %o3
    bnz copy_trap_table
    nop
    set TRAP_TABLE, %o0
    wrpr %o0, %g0, %tba

    # Clear the 1024-entry Micro-MMU root table (4 KiB at PAGE_TABLE).
    set PAGE_TABLE, %o1
    mov 512, %o2
clear_pt:
    stx %g0, [%o1 + 0]
    add %o1, 8, %o1
    dec %o2
    tst %o2
    bnz clear_pt
    nop

    # Identity mappings with 4 MiB pages.  PTE: V=1,R=2,W=4,X=8,U=0x10,
    # PFN in bits 31:22.
    set PAGE_TABLE, %o1
    mov 0x0F, %o2
    stw %o2, [%o1 + 0]           # 0x00000000: kernel RWX
    set 0x0040001F, %o2          # 0x00400000: user RWX + U
    stw %o2, [%o1 + 4]
    set 0x00800007, %o2          # 0x00800000: initrd, kernel RW
    stw %o2, [%o1 + 8]
    set 0x10000007, %o2          # 0x10000000: devices, kernel RW
    stw %o2, [%o1 + 256]         # PTE index 64 * 4 bytes

    # Enable the Micro-MMU: root table address | enable bit.
    set 0x30001, %o0
    wr %o0, %g0, %mmu
    membar 15

    # Hand off to Platform Expert. It never returns.
    call platform_init
    nop
boot_halt:
    wfi
    ba boot_halt
    nop

secondary_park:
    wfi
    ba secondary_park
    nop

# 32-byte trap table entry stub (position-independent absolute jump).  It runs
# with PSTATE.AG=1, so %g1 is an alternate global scratch register.
.align 8
trap_stub_template:
    sethi %hi(trap_common), %g1
    or %g1, %lo(trap_common), %g1
    jmp %g1
    nop
    nop
    nop
    nop
    nop
