#!/usr/bin/env bash
# End-to-end test runner for the Thingmabob / Kestrel T2M project.
# Runs the ISA conformance test, boots XNU-T2M, checks the T2X container,
# runs the vector microbenchmark, and simulates RTL when Icarus Verilog exists.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PY="${PYTHON:-python3}"
EMU="${EMU:-build/t2emu}"
IVERILOG_BIN="${IVERILOG:-iverilog}"
VVP_BIN="${VVP:-vvp}"
IVERILOG_ARGS_STR="${IVERILOG_ARGS:-}"
pass=0
fail=0
skip=0

pass_case() { echo "PASS  $1"; pass=$((pass + 1)); }
fail_case() { echo "FAIL  $1${2:+: $2}"; fail=$((fail + 1)); }
skip_case() { echo "SKIP  $1${2:+: $2}"; skip=$((skip + 1)); }

mkdir -p build
if ! make --no-print-directory emu kernel init build/isa_test.bin build/rtl_test.bin build/rtl_test.hex build/vector_bench.bin > build/test_build.log 2>&1; then
    echo "FAIL  build: see build/test_build.log"
    tail -30 build/test_build.log
    exit 1
fi

# 1. ISA conformance on the emulator.
if "$EMU" --kernel build/isa_test.bin > build/isa_test.out 2> build/isa_test.err; then
    pass_case "ISA v2.0 conformance (152 checks: full SPARC V9 integer/FPU/privileged ISA, SIMD, CRC32C, CAS/SWAP/LDSTUB, ASR, windows, traps, user mode, MMIO)"
else
    rc=$?
    fail_case "ISA v2.0 conformance" "emulator exit code $rc (failing test number = low byte); see build/isa_test.err"
fi

# 2. T2X container integrity (header, size, entry, CRC32C).
if "$PY" - <<'PY'
import struct
blob = open("build/init.t2x", "rb").read()
magic, load, entry, size, checksum, flags, version, reserved = struct.unpack_from("<4s7I", blob, 0)
assert magic == b"T2X1", magic
assert load == 0x00400000, hex(load)
assert entry == 0x00400000, hex(entry)
assert size == len(blob) - 32, (size, len(blob))
payload = blob[32:]
crc = 0xFFFFFFFF
for b in payload:
    crc ^= b
    for _ in range(8):
        crc = (crc >> 1) ^ (0x82F63B78 if crc & 1 else 0)
crc ^= 0xFFFFFFFF
assert crc == checksum, (hex(crc), hex(checksum))
assert version == 0x00010000
PY
then
    pass_case "T2X executable container and CRC32C header ($(stat -c%s build/init.t2x) bytes)"
else
    fail_case "T2X executable container"
fi

# 3. Boot XNU-T2M with the initrd and validate UART + stats JSON.
"$EMU" --kernel build/xnu-t2m.bin --init build/init.t2x --stats \
    --stats-json build/os_stats.json > build/os_uart.log 2> build/os_stats.txt
os_rc=$?
if "$PY" - "$os_rc" <<'PY'
import json, sys
rc = int(sys.argv[1])
uart = open("build/os_uart.log", encoding="utf-8", errors="replace").read()
stats = json.load(open("build/os_stats.json", encoding="utf-8"))
required = [
    "XNU-T2M 1.0 (Thingmabob) #1",
    "[boot] Kestrel T2M P-core: 4 strands, 64-bit SPARC V9 base + T2M mobile ISA v2.0",
    "[boot] Micro-MMU online",
    "[iokit] Thingmabob SoC 0x54484d42 rev 0x00010000",
    "[bsd] init: copied /sbin/init (T2X1) from initrd",
    "init: hello from user space on Thingmabob",
    'init: crc32c("123456789") = 0x00000000e3069283',
    "init: vadd.b8 demo = 0x0908070605040302",
    "init: exit 0",
    "worker-0: exit 0",
    "worker-1: exit 0",
    "[xnu] all tasks exited; Thingmabob poweroff",
]
missing = [line for line in required if line not in uart]
assert rc == 0, f"emulator exit code {rc}"
assert not missing, f"missing UART lines: {missing}"
assert stats.get("isa", "").startswith("T2M ISA v2.0"), stats.get("isa")
assert stats["exit_code"] == 0 and stats["stop_reason"] == "finisher", stats
assert stats["retired"] > 5000, stats["retired"]
assert stats["traps"] >= 10 and stats["syscalls"] >= 10, (stats["traps"], stats["syscalls"])
assert stats["timer_irqs"] >= 1, stats["timer_irqs"]
assert stats["wfi_count"] >= 1 and stats["idle_cycles"] > 0, (stats["wfi_count"], stats["idle_cycles"])
assert stats["classes"]["simd"] >= 1 and stats["classes"]["crc"] >= 3, stats["classes"]
assert "fp" in stats["classes"] and stats["classes"]["fp"] == 0, stats["classes"]
assert stats["hints"]["perf"] >= 1 and stats["hints"]["efficient"] >= 1, stats["hints"]
assert stats["energy"]["modeled"] is True and stats["energy"]["total_uj"] > 0, stats["energy"]
assert stats["strand_insns"][0] > 0
PY
then
    pass_case "XNU-T2M boot, 3 user threads, syscalls, timer preemption, WFI idle, clean poweroff"
else
    fail_case "XNU-T2M boot" "exit=$os_rc; see build/os_uart.log and build/os_stats.txt"
    tail -25 build/os_uart.log
fi

# 4. Four-strand test program on the emulator (same image as the RTL test).
if "$EMU" --kernel build/rtl_test.bin > /dev/null 2> build/rtl_emu.err; then
    pass_case "4-strand T2M base-ISA sum + vadd.b8 + CRC32C test on the emulator"
else
    fail_case "4-strand test on the emulator" "exit code $?; see build/rtl_emu.err"
fi

# 5. Vector bench: checksum must match and packed SIMD must be much faster in cycles.
"$EMU" --kernel build/vector_bench.bin > build/vector_bench.out 2> build/vector_bench.err
bench_rc=$?
if "$PY" - "$bench_rc" <<'PY'
import re, sys
rc = int(sys.argv[1])
out = open("build/vector_bench.out").read()
ms = re.search(r"scalar byte loop\s*:\s*cycles=0x([0-9a-fA-F]+)", out)
mv = re.search(r"vadd\.b8 \(8-lane\)\s*:\s*cycles=0x([0-9a-fA-F]+)", out)
assert rc == 0, f"bench exit code {rc}"
assert ms and mv, out
scalar, vector = int(ms.group(1), 16), int(mv.group(1), 16)
assert "checksum match   : yes" in out, out
assert vector * 4 < scalar, (scalar, vector)
print(f"      emulator cycles for 64 byte adds: scalar={scalar}, vadd.b8={vector} ({scalar/vector:.2f}x)")
PY
then
    pass_case "mobile ISA microbenchmark (vadd.b8 checksum matches scalar; cycles reduced)"
else
    fail_case "mobile ISA microbenchmark" "exit=$bench_rc; see build/vector_bench.out"
fi

# 6. RTL simulation with Icarus Verilog (skipped cleanly if not installed).
if command -v "$IVERILOG_BIN" > /dev/null 2>&1 && command -v "$VVP_BIN" > /dev/null 2>&1; then
    # shellcheck disable=SC2086
    if "$IVERILOG_BIN" $IVERILOG_ARGS_STR -g2005 -o build/rtl_test.vvp rtl/kestrel_t2m_core.v rtl/tb_kestrel.v > build/rtl_compile.log 2>&1 \
        && "$VVP_BIN" build/rtl_test.vvp +HEX=build/rtl_test.hex > build/rtl_test.log 2>&1 \
        && grep -q '^PASS:' build/rtl_test.log \
        && grep -q 'done flags  : 1 1 1 1' build/rtl_test.log; then
        cycles="$(grep '^PASS:' build/rtl_test.log | sed -n 's/.*cycle \([0-9]*\).*/\1/p')"
        pass_case "Kestrel T2M RTL prototype in Icarus Verilog (4 strands, ${cycles:-?} cycles)"
    else
        fail_case "Kestrel T2M RTL prototype" "see build/rtl_compile.log and build/rtl_test.log"
        tail -15 build/rtl_compile.log 2>/dev/null
        tail -15 build/rtl_test.log 2>/dev/null
    fi
else
    skip_case "Kestrel T2M RTL prototype" "Icarus Verilog not on PATH (set IVERILOG/VVP or install iverilog)"
fi

echo
echo "Summary: ${pass} passed, ${fail} failed, ${skip} skipped"
[ "$fail" -eq 0 ]
