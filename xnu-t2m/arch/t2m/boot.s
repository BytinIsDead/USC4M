# XNU-T2M architecture boot for Kestrel T2M.
# Address 0 is the reset vector for every hardware strand.
# Strand 0 boots the kernel; the other strands park in WFI.

_start:
    rdasr t0, threadid
    beqz t0, boot_primary
secondary_park:
    wfi
    j secondary_park

boot_primary:
    li sp, BOOT_STACK_TOP

    # Install the trap vector.
    li t0, trap_entry
    wrasr t0, tvec

    # Clear the 1024-entry Micro-MMU root table (4 KiB at PAGE_TABLE).
    li t0, PAGE_TABLE
    li t1, 512
clear_pt:
    sd zero, 0(t0)
    addi t0, t0, 8
    addi t1, t1, -1
    bnez t1, clear_pt

    # Build identity mappings with 4 MiB superpages.
    # PTE bits: V=1, R=2, W=4, X=8, U=16.
    li t0, PAGE_TABLE
    li t1, 0x0000000F            # 0x00000000: kernel RX/W
    sw t1, 0(t0)
    li t1, 0x0040001F            # 0x00400000: user RWX + U
    sw t1, 4(t0)
    li t1, 0x00800007            # 0x00800000: initrd, kernel RW
    sw t1, 8(t0)
    li t1, 0x10000007            # 0x10000000: Thingmabob devices, kernel RW
    sw t1, 256(t0)               # PTE index 64 * 4 bytes = 256

    # Enable the Micro-MMU: root table address | enable bit.
    li t0, 0xF0001
    wrasr t0, mmu
    fence

    # Hand off to Platform Expert. It never returns.
    call platform_init
boot_halt:
    wfi
    j boot_halt
