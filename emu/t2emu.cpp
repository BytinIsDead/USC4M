// t2emu - full-system emulator for the Kestrel T2M CPU and Thingmabob SoC.
// Implements T2M ISA v1.0: 4 hardware strands, privilege levels, traps, timer
// interrupts, the T2M Micro-MMU, packed SIMD, CRC32C, LR/SC atomics, WFI and
// power hints. This is a reference model for the XNU-T2M kernel and bare-metal
// programs. It is an emulator; the RTL prototype lives in rtl/.
#include <algorithm>
#include <cerrno>
#include <cinttypes>
#include <cmath>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <iterator>
#include <limits>
#include <sstream>
#include <string>
#include <vector>

namespace {

constexpr uint64_t RAM_SIZE = 64ULL * 1024 * 1024;
constexpr uint64_t MMIO_BASE = 0x10000000ULL;
constexpr uint64_t MMIO_SPAN = 0x10000ULL;       // decoded device window
constexpr uint64_t INITRD_ADDR = 0x00800000ULL;
constexpr int MAX_STRANDS = 4;
// Analytical energy model (illustrative, not measured): every retired
// instruction pays NJ_BASE_INSN plus one class surcharge below. Traps and
// WFI-idle cycles add their own terms. Keep docs/architecture.md in sync.
constexpr double CLOCK_HZ = 1.4e9;               // modeled P-core clock
constexpr double STATIC_POWER_MW = 42.0;         // modeled SoC static power
constexpr double NJ_BASE_INSN = 0.10;
constexpr double NJ_ALU = 0.08;
constexpr double NJ_MEM = 0.22;
constexpr double NJ_MUL = 0.30;
constexpr double NJ_SIMD = 0.12;
constexpr double NJ_CRC = 0.28;
constexpr double NJ_ATOMIC = 0.24;
constexpr double NJ_SYSTEM = 0.35;
constexpr double NJ_TRAP = 0.30;
constexpr double NJ_WFI_IDLE_CYCLE = 0.004;

// Device offsets from MMIO_BASE.
constexpr uint64_t DEV_UART = 0x0000;
constexpr uint64_t DEV_SYSINFO = 0x0800;
constexpr uint64_t DEV_TIMER = 0x1000;      // +0 mtime, +8..+0x28 mtimecmp[4]
constexpr uint64_t DEV_PMU = 0x2000;        // +0 dvfs_req, +8 energy_uj
constexpr uint64_t DEV_GPIO = 0x3000;       // +0 leds, +4 inputs
constexpr uint64_t DEV_FINISH = 0xFF00;     // +0 finisher (test/benchmark exit)

const char* const REG_NAMES[32] = {
    "zero", "t0", "t1", "t2", "t3", "t4", "t5", "t6",
    "a0", "a1", "a2", "a3", "a4", "a5", "a6", "a7",
    "s0", "s1", "s2", "s3", "s4", "s5", "s6", "s7",
    "s8", "s9", "s10", "s11", "s12", "s13", "sp", "ra",
};

inline int64_t sext(uint64_t v, int bits) {
    const uint64_t m = 1ULL << (bits - 1);
    return static_cast<int64_t>((v ^ m) - m);
}
inline uint64_t sext64(uint64_t v, int bits) {
    return static_cast<uint64_t>(sext(v, bits));
}

struct Strand {
    uint64_t x[32]{};
    uint64_t pc = 0;
    int priv = 1;                 // 0 user, 1 kernel
    uint64_t tvec = 0;
    uint64_t epc = 0;
    uint64_t cause = 0;
    uint64_t tval = 0;
    uint64_t ksp = 0;
    uint64_t hint = 0;
    uint64_t sstatus = 0;         // bit0 IE, bit1 PIE, bit2 PPRIV
    uint64_t mmu = 0;             // bit0 enable, bits[63:12] root
    uint64_t usp = 0;
    uint64_t mtimecmp = std::numeric_limits<uint64_t>::max();
    bool waiting = false;
    bool resv_valid = false;
    uint64_t resv_phys = 0;
    uint64_t insns = 0;
};

struct Stats {
    uint64_t retired = 0;
    uint64_t traps = 0;
    uint64_t timer_irqs = 0;
    uint64_t syscalls = 0;
    uint64_t wfi_count = 0;
    uint64_t idle_cycles = 0;
    uint64_t cls_alu = 0, cls_mul = 0, cls_mem = 0, cls_simd = 0, cls_crc = 0;
    uint64_t cls_branch = 0, cls_atomic = 0, cls_system = 0;
    uint64_t hints[4]{};          // indexed by hint value 0..2; [3] = other
    uint64_t last_hint = 0;
    double dyn_energy_nj = 0.0;
};

class Machine {
public:
    std::vector<uint8_t> ram;
    Strand st[MAX_STRANDS];
    int num_strands = MAX_STRANDS;
    Stats stats;
    uint64_t mtime = 0;
    uint64_t max_cycles = 20000000;
    uint64_t next_strand = 0;
    uint8_t mmio[MMIO_SPAN]{};
    bool trace = false;
    bool quiet = false;
    bool finished = false;
    int exit_code = 0;
    std::string stop_reason = "running";
    std::string uart_log;

    Machine() : ram(RAM_SIZE, 0) {
        init_devices();
    }

    void init_devices() {
        // System information block: SoC ID "THMB", revision 1.0.
        mmio[DEV_SYSINFO + 0] = 0x42; // B
        mmio[DEV_SYSINFO + 1] = 0x4D; // M
        mmio[DEV_SYSINFO + 2] = 0x48; // H
        mmio[DEV_SYSINFO + 3] = 0x54; // T
        mmio[DEV_SYSINFO + 4] = 0x00;
        mmio[DEV_SYSINFO + 5] = 0x00;
        mmio[DEV_SYSINFO + 6] = 0x01;
        mmio[DEV_SYSINFO + 7] = 0x00;
        // UART status: TX ready (bit 0).
        mmio[DEV_UART + 4] = 0x01;
        // GPIO input switches: fixed pattern.
        mmio[DEV_GPIO + 4] = 0x5A;
    }

    static double static_energy_nj(uint64_t cycles) {
        const double seconds = static_cast<double>(cycles) / CLOCK_HZ;
        return STATIC_POWER_MW * seconds * 1.0e6; // mW * s * 1e6 = nJ
    }

    double total_energy_nj() const {
        return stats.dyn_energy_nj + static_energy_nj(mtime);
    }

    uint64_t energy_uj() const {
        const double uj = total_energy_nj() / 1000.0;
        return uj < 0 ? 0 : static_cast<uint64_t>(uj);
    }

    // ---------------- Physical memory ----------------
    uint32_t ram_read32(uint64_t a) const {
        return static_cast<uint32_t>(ram[a]) | (static_cast<uint32_t>(ram[a + 1]) << 8) |
               (static_cast<uint32_t>(ram[a + 2]) << 16) | (static_cast<uint32_t>(ram[a + 3]) << 24);
    }
    uint64_t ram_read(uint64_t a, int width) const {
        uint64_t v = 0;
        for (int i = 0; i < width; ++i) v |= static_cast<uint64_t>(ram[a + i]) << (8 * i);
        return v;
    }
    void ram_write(uint64_t a, int width, uint64_t v) {
        for (int i = 0; i < width; ++i) ram[a + i] = static_cast<uint8_t>((v >> (8 * i)) & 0xFF);
    }

    bool load_file(const std::string& path, uint64_t addr, size_t max_len, size_t* loaded = nullptr) {
        std::ifstream f(path, std::ios::binary);
        if (!f) return false;
        f.seekg(0, std::ios::end);
        std::streamoff len = f.tellg();
        f.seekg(0, std::ios::beg);
        if (len < 0) return false;
        if (addr >= RAM_SIZE) return false;
        size_t n = static_cast<size_t>(len);
        if (n > max_len) n = max_len;
        if (addr + n > RAM_SIZE) n = static_cast<size_t>(RAM_SIZE - addr);
        f.read(reinterpret_cast<char*>(ram.data() + addr), static_cast<std::streamsize>(n));
        if (loaded) *loaded = static_cast<size_t>(f.gcount());
        return static_cast<size_t>(f.gcount()) == n || f.eof();
    }

    // ---------------- MMIO ----------------
    uint8_t mmio_read_byte(uint64_t off) {
        off &= (MMIO_SPAN - 1);
        if (off >= DEV_UART && off < DEV_UART + 4) return 0; // TX register reads 0
        if (off >= DEV_TIMER + 0 && off < DEV_TIMER + 8) {
            return static_cast<uint8_t>((mtime >> (8 * (off - DEV_TIMER))) & 0xFF);
        }
        if (off >= DEV_TIMER + 8 && off < DEV_TIMER + 8 + 8 * MAX_STRANDS) {
            uint64_t rel = off - (DEV_TIMER + 8);
            int idx = static_cast<int>(rel / 8);
            int sh = static_cast<int>(rel % 8);
            return static_cast<uint8_t>((st[idx].mtimecmp >> (8 * sh)) & 0xFF);
        }
        if (off >= DEV_PMU + 8 && off < DEV_PMU + 16) {
            uint64_t e = energy_uj();
            return static_cast<uint8_t>((e >> (8 * (off - (DEV_PMU + 8)))) & 0xFF);
        }
        return mmio[off];
    }

    void mmio_write_byte(uint64_t off, uint8_t val) {
        off &= (MMIO_SPAN - 1);
        if (off >= DEV_UART && off < DEV_UART + 4) {
            if (off == DEV_UART) emit_uart(val);
            return;
        }
        if (off >= DEV_UART + 4 && off < DEV_UART + 8) return; // status is read-only
        if (off >= DEV_SYSINFO && off < DEV_SYSINFO + 8) return; // SOC_ID/revision are read-only
        if (off >= DEV_GPIO + 4 && off < DEV_GPIO + 8) return; // input straps are read-only
        if (off >= DEV_TIMER && off < DEV_TIMER + 8) {
            int sh = static_cast<int>(8 * (off - DEV_TIMER));
            mtime = (mtime & ~(0xFFULL << sh)) | (static_cast<uint64_t>(val) << sh);
            return;
        }
        if (off >= DEV_TIMER + 8 && off < DEV_TIMER + 8 + 8 * MAX_STRANDS) {
            uint64_t rel = off - (DEV_TIMER + 8);
            int idx = static_cast<int>(rel / 8);
            int sh = static_cast<int>(8 * (rel % 8));
            st[idx].mtimecmp = (st[idx].mtimecmp & ~(0xFFULL << sh)) | (static_cast<uint64_t>(val) << sh);
            return;
        }
        if (off >= DEV_PMU + 8 && off < DEV_PMU + 16) return; // energy is read-only
        mmio[off] = val;
    }

    uint64_t mmio_read(uint64_t pa, int width) {
        uint64_t off = pa - MMIO_BASE;
        uint64_t v = 0;
        for (int i = 0; i < width; ++i) v |= static_cast<uint64_t>(mmio_read_byte(off + i)) << (8 * i);
        return v;
    }

    void mmio_write(uint64_t pa, int width, uint64_t v) {
        uint64_t off = pa - MMIO_BASE;
        // Finisher: any store stops the simulation with exit code = low byte.
        if (off >= DEV_FINISH && off < DEV_FINISH + 8) {
            finished = true;
            exit_code = static_cast<int>(v & 0xFF);
            stop_reason = "finisher";
            return;
        }
        for (int i = 0; i < width; ++i) mmio_write_byte(off + i, static_cast<uint8_t>((v >> (8 * i)) & 0xFF));
    }

    void emit_uart(uint8_t ch) {
        if (uart_log.size() < 4 * 1024 * 1024) uart_log.push_back(static_cast<char>(ch));
        if (!quiet) {
            std::fputc(static_cast<unsigned char>(ch), stdout);
            if (ch == '\n' || ch == '\r') std::fflush(stdout);
        }
    }

    // ---------------- Address translation ----------------
    enum Access { ACC_READ = 0, ACC_WRITE = 1, ACC_EXEC = 2 };

    bool translate(Strand& s, uint64_t va, Access acc, uint64_t& pa, uint32_t& cause) {
        if ((s.mmu & 1ULL) == 0) {
            if (acc == ACC_EXEC) {
                if (va < RAM_SIZE) { pa = va; return true; }
                cause = 3;
                return false;
            }
            if (va < RAM_SIZE || (va >= MMIO_BASE && va < MMIO_BASE + MMIO_SPAN)) {
                pa = va;
                return true;
            }
            cause = 3;
            return false;
        }
        if (va >> 32) { cause = 4; return false; }
        const uint64_t vpn = (va >> 22) & 0x3FFULL;
        const uint64_t root = s.mmu & ~0xFFFULL;
        const uint64_t pte_addr = root + vpn * 4;
        if (root >= RAM_SIZE || pte_addr + 4 > RAM_SIZE) { cause = 3; return false; }
        const uint32_t pte = ram_read32(pte_addr);
        if ((pte & 1u) == 0) { cause = 4; return false; }
        bool perm = false;
        if (acc == ACC_READ) perm = (pte & 2u) != 0;
        else if (acc == ACC_WRITE) perm = (pte & 4u) != 0;
        else perm = (pte & 8u) != 0;
        if (!perm) { cause = 4; return false; }
        if (s.priv == 0 && (pte & 16u) == 0) { cause = 4; return false; }
        pa = (static_cast<uint64_t>(pte) & 0xFFC00000ULL) | (va & 0x3FFFFFULL);
        if (acc == ACC_EXEC) {
            if (pa >= RAM_SIZE) { cause = 3; return false; }
        } else {
            if (!(pa < RAM_SIZE || (pa >= MMIO_BASE && pa < MMIO_BASE + MMIO_SPAN))) {
                cause = 3;
                return false;
            }
        }
        return true;
    }

    bool mem_read(Strand& s, uint64_t va, int width, uint64_t& out, uint32_t& cause, uint64_t& fault_va,
                  uint64_t* out_pa = nullptr) {
        if ((va & static_cast<uint64_t>(width - 1)) != 0) {
            cause = 3; fault_va = va; return false;
        }
        uint64_t pa = 0;
        if (!translate(s, va, ACC_READ, pa, cause)) { fault_va = va; return false; }
        if (pa < RAM_SIZE) {
            if (static_cast<uint64_t>(width) > RAM_SIZE - pa) { cause = 3; fault_va = va; return false; }
            if (out_pa) *out_pa = pa;
            out = ram_read(pa, width);
            return true;
        }
        if (pa >= MMIO_BASE && pa + static_cast<uint64_t>(width) <= MMIO_BASE + MMIO_SPAN) {
            if (out_pa) *out_pa = pa;
            out = mmio_read(pa, width);
            return true;
        }
        cause = 3; fault_va = va;
        return false;
    }

    bool mem_write(Strand& s, uint64_t va, int width, uint64_t value, uint32_t& cause, uint64_t& fault_va) {
        if ((va & static_cast<uint64_t>(width - 1)) != 0) {
            cause = 3; fault_va = va; return false;
        }
        uint64_t pa = 0;
        if (!translate(s, va, ACC_WRITE, pa, cause)) { fault_va = va; return false; }
        if (pa < RAM_SIZE) {
            if (static_cast<uint64_t>(width) > RAM_SIZE - pa) { cause = 3; fault_va = va; return false; }
            ram_write(pa, width, value);
            return true;
        }
        if (pa >= MMIO_BASE && pa + static_cast<uint64_t>(width) <= MMIO_BASE + MMIO_SPAN) {
            mmio_write(pa, width, value);
            return true;
        }
        cause = 3; fault_va = va;
        return false;
    }

    bool fetch(Strand& s, uint32_t& insn, uint32_t& cause, uint64_t& fault_va) {
        if ((s.pc & 3ULL) != 0) { cause = 3; fault_va = s.pc; return false; }
        uint64_t pa = 0;
        if (!translate(s, s.pc, ACC_EXEC, pa, cause)) { fault_va = s.pc; return false; }
        if (pa + 4 > RAM_SIZE) { cause = 3; fault_va = s.pc; return false; }
        insn = ram_read32(pa);
        return true;
    }

    // ---------------- Traps and CSRs ----------------
    void enter_trap(Strand& s, bool next_pc, uint32_t cause, uint64_t tval) {
        s.epc = next_pc ? s.pc + 4 : s.pc;
        s.cause = cause;
        s.tval = tval;
        const uint64_t old_ie = s.sstatus & 1ULL;
        const int old_priv = s.priv;
        if (s.priv == 0) {
            s.usp = s.x[30];
            s.x[30] = s.ksp;
        }
        s.sstatus = (old_ie ? 2ULL : 0ULL) | (old_priv ? 4ULL : 0ULL);
        s.priv = 1;
        s.pc = s.tvec;
        s.resv_valid = false;
        stats.traps++;
        stats.dyn_energy_nj += NJ_TRAP;
    }

    void fault(Strand& s, uint32_t cause, uint64_t tval) {
        enter_trap(s, false, cause, tval);
    }

    bool asr_readable_user(uint64_t idx) const { return idx == 0 || idx == 6 || idx == 7; }
    bool asr_writable_user(uint64_t idx) const { return idx == 6; }

    uint64_t read_asr(Strand& s, int tid, uint64_t idx) {
        switch (idx) {
            case 0: return static_cast<uint64_t>(tid) & 0xFFULL; // core_id 0
            case 1: return s.tvec;
            case 2: return s.epc;
            case 3: return s.cause;
            case 4: return s.tval;
            case 5: return s.ksp;
            case 6: return s.hint;
            case 7: return mtime;
            case 8: return s.sstatus;
            case 9: return s.mmu;
            case 10: return s.usp;
            default: return 0;
        }
    }

    void write_asr(Strand& s, uint64_t idx, uint64_t val) {
        switch (idx) {
            case 6:
                s.hint = val & 0xFFFFFFFFULL;
                stats.last_hint = s.hint;
                if (s.hint <= 2) stats.hints[s.hint]++; else stats.hints[3]++;
                break;
            case 1: s.tvec = val; break;
            case 2: s.epc = val; break;
            case 5: s.ksp = val; break;
            case 8: s.sstatus = val & 7ULL; break;
            case 9: s.mmu = val; break;
            case 10: s.usp = val; break;
            default: break; // read-only or reserved ASRs ignore writes
        }
    }

    // ---------------- CRC32C ----------------
    static uint32_t crc32c_byte(uint32_t crc, uint8_t data) {
        crc ^= data;
        for (int i = 0; i < 8; ++i) crc = (crc >> 1) ^ ((crc & 1u) ? 0x82F63B78u : 0u);
        return crc;
    }

    // ---------------- SIMD helpers ----------------
    static uint64_t vadd_b8(uint64_t a, uint64_t b) {
        uint64_t r = 0;
        for (int i = 0; i < 8; ++i) {
            uint64_t lane = ((a >> (8 * i)) + (b >> (8 * i))) & 0xFFULL;
            r |= lane << (8 * i);
        }
        return r;
    }
    static uint64_t vsub_b8(uint64_t a, uint64_t b) {
        uint64_t r = 0;
        for (int i = 0; i < 8; ++i) {
            uint64_t lane = (((a >> (8 * i)) & 0xFFULL) - ((b >> (8 * i)) & 0xFFULL)) & 0xFFULL;
            r |= lane << (8 * i);
        }
        return r;
    }
    static uint64_t vmul_b8(uint64_t a, uint64_t b) {
        uint64_t r = 0;
        for (int i = 0; i < 8; ++i) {
            uint64_t x = (a >> (8 * i)) & 0xFFULL, y = (b >> (8 * i)) & 0xFFULL;
            r |= ((x * y) & 0xFFULL) << (8 * i);
        }
        return r;
    }
    static uint64_t vmax_u8(uint64_t a, uint64_t b) {
        uint64_t r = 0;
        for (int i = 0; i < 8; ++i) {
            uint64_t x = (a >> (8 * i)) & 0xFFULL, y = (b >> (8 * i)) & 0xFFULL;
            r |= std::max(x, y) << (8 * i);
        }
        return r;
    }
    static uint64_t vmin_u8(uint64_t a, uint64_t b) {
        uint64_t r = 0;
        for (int i = 0; i < 8; ++i) {
            uint64_t x = (a >> (8 * i)) & 0xFFULL, y = (b >> (8 * i)) & 0xFFULL;
            r |= std::min(x, y) << (8 * i);
        }
        return r;
    }
    static uint64_t vadd_h4(uint64_t a, uint64_t b) {
        uint64_t r = 0;
        for (int i = 0; i < 4; ++i) {
            uint64_t lane = ((a >> (16 * i)) + (b >> (16 * i))) & 0xFFFFULL;
            r |= lane << (16 * i);
        }
        return r;
    }
    static uint64_t vsub_h4(uint64_t a, uint64_t b) {
        uint64_t r = 0;
        for (int i = 0; i < 4; ++i) {
            uint64_t lane = (((a >> (16 * i)) & 0xFFFFULL) - ((b >> (16 * i)) & 0xFFFFULL)) & 0xFFFFULL;
            r |= lane << (16 * i);
        }
        return r;
    }
    static uint64_t vadd_w2(uint64_t a, uint64_t b) {
        uint64_t lo = ((a & 0xFFFFFFFFULL) + (b & 0xFFFFFFFFULL)) & 0xFFFFFFFFULL;
        uint64_t hi = (((a >> 32) & 0xFFFFFFFFULL) + ((b >> 32) & 0xFFFFFFFFULL)) & 0xFFFFFFFFULL;
        return lo | (hi << 32);
    }
    static uint64_t vsub_w2(uint64_t a, uint64_t b) {
        uint64_t lo = ((a & 0xFFFFFFFFULL) - (b & 0xFFFFFFFFULL)) & 0xFFFFFFFFULL;
        uint64_t hi = (((a >> 32) & 0xFFFFFFFFULL) - ((b >> 32) & 0xFFFFFFFFULL)) & 0xFFFFFFFFULL;
        return lo | (hi << 32);
    }

    // ---------------- Disassembler for trace ----------------
    std::string disasm(uint32_t w) const {
        char buf[160];
        const uint32_t op = (w >> 24) & 0xFF;
        const int rd = (w >> 19) & 31, rs1 = (w >> 14) & 31, rs2 = (w >> 9) & 31;
        auto rn = [](int r) { return REG_NAMES[r & 31]; };
        auto I14 = [&](int64_t& v) { v = sext(w & 0x3FFF, 14); };
        auto U14 = [&]() -> unsigned { return w & 0x3FFF; };
        int64_t imm;
        switch (op) {
            case 0x00: std::snprintf(buf, sizeof buf, "sethi %s, 0x%x", rn(rd), w & 0x7FFFF); break;
            case 0x01: std::snprintf(buf, sizeof buf, "add %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x02: std::snprintf(buf, sizeof buf, "sub %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x03: std::snprintf(buf, sizeof buf, "and %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x04: std::snprintf(buf, sizeof buf, "or %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x05: std::snprintf(buf, sizeof buf, "xor %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x06: std::snprintf(buf, sizeof buf, "sll %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x07: std::snprintf(buf, sizeof buf, "srl %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x08: std::snprintf(buf, sizeof buf, "sra %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x09: std::snprintf(buf, sizeof buf, "slt %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x0A: std::snprintf(buf, sizeof buf, "sltu %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x0B: std::snprintf(buf, sizeof buf, "mul %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x10: I14(imm); std::snprintf(buf, sizeof buf, "addi %s, %s, %" PRId64, rn(rd), rn(rs1), imm); break;
            case 0x11: std::snprintf(buf, sizeof buf, "andi %s, %s, %u", rn(rd), rn(rs1), U14()); break;
            case 0x12: std::snprintf(buf, sizeof buf, "ori %s, %s, %u", rn(rd), rn(rs1), U14()); break;
            case 0x13: std::snprintf(buf, sizeof buf, "xori %s, %s, %u", rn(rd), rn(rs1), U14()); break;
            case 0x14: I14(imm); std::snprintf(buf, sizeof buf, "slti %s, %s, %" PRId64, rn(rd), rn(rs1), imm); break;
            case 0x15: I14(imm); std::snprintf(buf, sizeof buf, "sltiu %s, %s, %" PRId64, rn(rd), rn(rs1), imm); break;
            case 0x16: std::snprintf(buf, sizeof buf, "slli %s, %s, %u", rn(rd), rn(rs1), U14()); break;
            case 0x17: std::snprintf(buf, sizeof buf, "srli %s, %s, %u", rn(rd), rn(rs1), U14()); break;
            case 0x18: std::snprintf(buf, sizeof buf, "srai %s, %s, %u", rn(rd), rn(rs1), U14()); break;
            case 0x20: case 0x21: case 0x22: case 0x23: case 0x24: case 0x25: case 0x26: {
                static const char* nm[] = {"lb", "lbu", "lh", "lhu", "lw", "lwu", "ld"};
                I14(imm);
                std::snprintf(buf, sizeof buf, "%s %s, [%s%+" PRId64 "]", nm[op - 0x20], rn(rd), rn(rs1), imm);
                break;
            }
            case 0x27: std::snprintf(buf, sizeof buf, "lr.d %s, [%s]", rn(rd), rn(rs1)); break;
            case 0x28: std::snprintf(buf, sizeof buf, "sc.d %s, %s, [%s]", rn(rd), rn(rs2), rn(rs1)); break;
            case 0x29: std::snprintf(buf, sizeof buf, "fence"); break;
            case 0x30: case 0x31: case 0x32: case 0x33: {
                static const char* nm[] = {"sb", "sh", "sw", "sd"};
                I14(imm);
                std::snprintf(buf, sizeof buf, "%s %s, [%s%+" PRId64 "]", nm[op - 0x30], rn(rd), rn(rs1), imm);
                break;
            }
            case 0x40: {
                const int cond = (w >> 20) & 15;
                const int64_t off = sext(w & 0x3FF, 10) * 4;
                if (cond == 0xA) std::snprintf(buf, sizeof buf, "b %+" PRId64, off);
                else std::snprintf(buf, sizeof buf, "br.cond%d %s, %s, %+" PRId64, cond, rn((w >> 15) & 31), rn((w >> 10) & 31), off);
                break;
            }
            case 0x41: std::snprintf(buf, sizeof buf, "jal %s, %+" PRId64, rn(rd), sext(w & 0x7FFFF, 19) * 4); break;
            case 0x42: I14(imm); std::snprintf(buf, sizeof buf, "jalr %s, %s, %+" PRId64, rn(rd), rn(rs1), imm); break;
            case 0x50: std::snprintf(buf, sizeof buf, "rdasr %s, %u", rn(rd), U14()); break;
            case 0x51: std::snprintf(buf, sizeof buf, "wrasr %s, %u", rn(rs1), U14()); break;
            case 0x52: std::snprintf(buf, sizeof buf, "trap %u", U14()); break;
            case 0x53: std::snprintf(buf, sizeof buf, "sret"); break;
            case 0x54: std::snprintf(buf, sizeof buf, "wfi"); break;
            case 0x55: std::snprintf(buf, sizeof buf, "hint %u", U14()); break;
            case 0x60: std::snprintf(buf, sizeof buf, "vadd.b8 %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x61: std::snprintf(buf, sizeof buf, "vsub.b8 %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x62: std::snprintf(buf, sizeof buf, "vmul.b8 %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x63: std::snprintf(buf, sizeof buf, "vmax.u8 %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x64: std::snprintf(buf, sizeof buf, "vmin.u8 %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x65: std::snprintf(buf, sizeof buf, "vadd.h4 %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x66: std::snprintf(buf, sizeof buf, "vsub.h4 %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x67: std::snprintf(buf, sizeof buf, "vadd.w2 %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x68: std::snprintf(buf, sizeof buf, "vsub.w2 %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x69: std::snprintf(buf, sizeof buf, "crc32.b %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            case 0x6A: std::snprintf(buf, sizeof buf, "crc32.w %s, %s, %s", rn(rd), rn(rs1), rn(rs2)); break;
            default: std::snprintf(buf, sizeof buf, "unknown 0x%02x", op); break;
        }
        return std::string(buf);
    }

    // ---------------- Execute one instruction on a strand ----------------
    void setreg(Strand& s, int rd, uint64_t v) {
        if (rd != 0) s.x[rd] = v;
    }

    void step_strand(int tid) {
        Strand& s = st[tid];

        // Wake from WFI when the strand's timer deadline is reached.
        if (s.waiting && mtime >= s.mtimecmp) s.waiting = false;

        // Interrupts are taken before fetch when IE = 1.
        if ((s.sstatus & 1ULL) && mtime >= s.mtimecmp) {
            enter_trap(s, false, 0x10, 0);
            stats.timer_irqs++;
            mtime += 1;
            return;
        }

        uint32_t insn = 0, cause = 0;
        uint64_t fault_va = 0;
        if (!fetch(s, insn, cause, fault_va)) {
            if (trace) std::fprintf(stderr, "[trace] t%d k pc=0x%016" PRIx64 " fetch-fault cause=%u va=0x%" PRIx64 "\n", tid, s.pc, cause, fault_va);
            fault(s, cause, fault_va);
            mtime += 1;
            return;
        }
        if (trace) {
            std::fprintf(stderr, "[trace] t%d %c pc=0x%016" PRIx64 ": %08x  %s\n", tid, s.priv ? 'k' : 'u', s.pc, insn, disasm(insn).c_str());
        }

        const uint32_t op = (insn >> 24) & 0xFF;
        const int rd = (insn >> 19) & 31;
        const int rs1 = (insn >> 14) & 31;
        const int rs2 = (insn >> 9) & 31;
        const uint64_t a = s.x[rs1];
        const uint64_t b = s.x[rs2];
        const uint64_t imm14s = sext64(insn & 0x3FFF, 14);
        const uint64_t imm14u = insn & 0x3FFF;
        uint64_t next_pc = s.pc + 4;
        double e = NJ_BASE_INSN;
        bool ok = true;

        auto trap_now = [&](uint32_t c, uint64_t tv, bool next) {
            enter_trap(s, next, c, tv);
            ok = false;
        };

        // --- System / ASR privilege handling ---
        if (op == 0x50 || op == 0x51) {
            const uint64_t idx = imm14u;
            if (op == 0x50) {
                if (s.priv == 0 && !asr_readable_user(idx)) {
                    trap_now(5, 0, false);
                } else {
                    setreg(s, rd, read_asr(s, tid, idx));
                    stats.cls_system++; e += NJ_SYSTEM;
                }
            } else {
                if (s.priv == 0 && !asr_writable_user(idx)) {
                    trap_now(5, 0, false);
                } else {
                    // For wrasr, the value field is rs1 (bits 18:14).
                    write_asr(s, idx, a);
                    stats.cls_system++; e += NJ_SYSTEM;
                }
            }
            if (!ok) { mtime += 1; return; }
        }

        if (ok) {
            switch (op) {
                case 0x00: { // SETHI
                    const uint64_t imm19 = insn & 0x7FFFF;
                    const uint64_t v32 = (imm19 << 13) & 0xFFFFFFFFULL;
                    setreg(s, rd, sext64(v32, 32));
                    stats.cls_alu++; e += NJ_ALU;
                    break;
                }
                case 0x01: setreg(s, rd, a + b); stats.cls_alu++; e += NJ_ALU; break;
                case 0x02: setreg(s, rd, a - b); stats.cls_alu++; e += NJ_ALU; break;
                case 0x03: setreg(s, rd, a & b); stats.cls_alu++; e += NJ_ALU; break;
                case 0x04: setreg(s, rd, a | b); stats.cls_alu++; e += NJ_ALU; break;
                case 0x05: setreg(s, rd, a ^ b); stats.cls_alu++; e += NJ_ALU; break;
                case 0x06: setreg(s, rd, a << (b & 63)); stats.cls_alu++; e += NJ_ALU; break;
                case 0x07: setreg(s, rd, a >> (b & 63)); stats.cls_alu++; e += NJ_ALU; break;
                case 0x08: setreg(s, rd, static_cast<uint64_t>(static_cast<int64_t>(a) >> (b & 63))); stats.cls_alu++; e += NJ_ALU; break;
                case 0x09: setreg(s, rd, static_cast<int64_t>(a) < static_cast<int64_t>(b) ? 1 : 0); stats.cls_alu++; e += NJ_ALU; break;
                case 0x0A: setreg(s, rd, a < b ? 1 : 0); stats.cls_alu++; e += NJ_ALU; break;
                case 0x0B: setreg(s, rd, a * b); stats.cls_mul++; e += NJ_MUL; break;
                case 0x10: setreg(s, rd, a + imm14s); stats.cls_alu++; e += NJ_ALU; break;
                case 0x11: setreg(s, rd, a & imm14u); stats.cls_alu++; e += NJ_ALU; break;
                case 0x12: setreg(s, rd, a | imm14u); stats.cls_alu++; e += NJ_ALU; break;
                case 0x13: setreg(s, rd, a ^ imm14u); stats.cls_alu++; e += NJ_ALU; break;
                case 0x14: setreg(s, rd, static_cast<int64_t>(a) < static_cast<int64_t>(imm14s) ? 1 : 0); stats.cls_alu++; e += NJ_ALU; break;
                case 0x15: setreg(s, rd, a < imm14s ? 1 : 0); stats.cls_alu++; e += NJ_ALU; break;
                case 0x16: setreg(s, rd, a << (imm14u & 63)); stats.cls_alu++; e += NJ_ALU; break;
                case 0x17: setreg(s, rd, a >> (imm14u & 63)); stats.cls_alu++; e += NJ_ALU; break;
                case 0x18: setreg(s, rd, static_cast<uint64_t>(static_cast<int64_t>(a) >> (imm14u & 63))); stats.cls_alu++; e += NJ_ALU; break;
                case 0x20: case 0x21: case 0x22: case 0x23: case 0x24: case 0x25: case 0x26: {
                    const int width = (op == 0x26) ? 8 : (op == 0x24 || op == 0x25) ? 4 : (op == 0x22 || op == 0x23) ? 2 : 1;
                    const uint64_t ea = a + imm14s;
                    uint64_t v = 0;
                    uint32_t fc = 0; uint64_t fv = 0;
                    if (!mem_read(s, ea, width, v, fc, fv)) {
                        trap_now(fc, fv, false);
                    } else {
                        if (op == 0x20) v = sext64(v, 8);
                        else if (op == 0x22) v = sext64(v, 16);
                        else if (op == 0x24) v = sext64(v, 32);
                        setreg(s, rd, v);
                        stats.cls_mem++; e += NJ_MEM;
                    }
                    break;
                }
                case 0x27: { // LR.D
                    const uint64_t ea = a;
                    uint64_t v = 0, pa = 0;
                    uint32_t fc = 0; uint64_t fv = 0;
                    if (!mem_read(s, ea, 8, v, fc, fv, &pa)) {
                        trap_now(fc, fv, false);
                    } else {
                        s.resv_valid = true;
                        s.resv_phys = pa;
                        setreg(s, rd, v);
                        stats.cls_atomic++; e += NJ_ATOMIC;
                    }
                    break;
                }
                case 0x28: { // SC.D
                    const uint64_t ea = a;
                    if ((ea & 7ULL) != 0) {
                        trap_now(3, ea, false);
                        break;
                    }
                    uint64_t pa = 0; uint32_t tc = 0;
                    if (!translate(s, ea, ACC_WRITE, pa, tc)) {
                        trap_now(tc, ea, false);
                        break;
                    }
                    bool success = s.resv_valid && s.resv_phys == pa;
                    s.resv_valid = false;
                    if (success) {
                        uint32_t fc = 0; uint64_t fv = 0;
                        if (!mem_write(s, ea, 8, b, fc, fv)) {
                            trap_now(fc, fv, false);
                            break;
                        }
                    }
                    setreg(s, rd, success ? 1 : 0);
                    stats.cls_atomic++; e += NJ_ATOMIC;
                    break;
                }
                case 0x29: // FENCE
                    stats.cls_system++; e += NJ_SYSTEM;
                    break;
                case 0x30: case 0x31: case 0x32: case 0x33: {
                    // S-type: the store data register is in bits [23:19] (the rd field).
                    const uint64_t store_val = s.x[rd];
                    const int width = (op == 0x33) ? 8 : (op == 0x32) ? 4 : (op == 0x31) ? 2 : 1;
                    const uint64_t ea = a + imm14s;
                    uint32_t fc = 0; uint64_t fv = 0;
                    if (!mem_write(s, ea, width, store_val, fc, fv)) {
                        trap_now(fc, fv, false);
                    } else {
                        stats.cls_mem++; e += NJ_MEM;
                    }
                    break;
                }
                case 0x40: { // BRANCH
                    const int cond = (insn >> 20) & 15;
                    const int brs1 = (insn >> 15) & 31, brs2 = (insn >> 10) & 31;
                    const uint64_t va = s.x[brs1], vb = s.x[brs2];
                    const int64_t sa = static_cast<int64_t>(va), sb = static_cast<int64_t>(vb);
                    bool take = false;
                    switch (cond) {
                        case 0x0: take = va == vb; break;
                        case 0x1: take = va != vb; break;
                        case 0x2: take = sa < sb; break;
                        case 0x3: take = sa >= sb; break;
                        case 0x4: take = va < vb; break;
                        case 0x5: take = va >= vb; break;
                        case 0x6: take = sa > sb; break;
                        case 0x7: take = sa <= sb; break;
                        case 0x8: take = va > vb; break;
                        case 0x9: take = va <= vb; break;
                        case 0xA: take = true; break;
                        default: trap_now(2, 0, false); break;
                    }
                    if (ok) {
                        if (take) next_pc = s.pc + (sext64(insn & 0x3FF, 10) << 2);
                        stats.cls_branch++;
                    }
                    break;
                }
                case 0x41: // JAL
                    setreg(s, rd, s.pc + 4);
                    next_pc = s.pc + (sext64(insn & 0x7FFFF, 19) << 2);
                    stats.cls_branch++;
                    break;
                case 0x42: { // JALR
                    const uint64_t target = (a + imm14s) & ~1ULL;
                    setreg(s, rd, s.pc + 4);
                    next_pc = target;
                    stats.cls_branch++;
                    break;
                }
                case 0x50: case 0x51:
                    break; // already handled above
                case 0x52: { // TRAP
                    const uint64_t imm = imm14u;
                    uint32_t c = (imm == 0) ? 0u : (imm == 1) ? 1u : static_cast<uint32_t>(0x20 + imm);
                    if (imm == 0) stats.syscalls++;
                    trap_now(c, 0, true);
                    break;
                }
                case 0x53: { // SRET
                    if (s.priv == 0) {
                        trap_now(5, 0, false);
                    } else {
                        const uint64_t new_ie = (s.sstatus >> 1) & 1ULL;
                        const uint64_t new_priv = (s.sstatus >> 2) & 1ULL;
                        s.pc = s.epc;
                        s.priv = static_cast<int>(new_priv);
                        s.sstatus = new_ie; // IE=PIE, PIE=0, PPRIV=0
                        if (s.priv == 0) s.x[30] = s.usp;
                        s.resv_valid = false;
                        stats.cls_system++; e += NJ_SYSTEM;
                        ok = true;
                        next_pc = s.pc;
                    }
                    break;
                }
                case 0x54: { // WFI (allowed in user and kernel mode)
                    s.waiting = true;
                    stats.wfi_count++;
                    stats.cls_system++; e += NJ_SYSTEM;
                    break;
                }
                case 0x55: { // HINT
                    s.hint = imm14u;
                    stats.last_hint = s.hint;
                    if (s.hint <= 2) stats.hints[s.hint]++; else stats.hints[3]++;
                    stats.cls_system++; e += NJ_SYSTEM;
                    break;
                }
                case 0x60: setreg(s, rd, vadd_b8(a, b)); stats.cls_simd++; e += NJ_SIMD; break;
                case 0x61: setreg(s, rd, vsub_b8(a, b)); stats.cls_simd++; e += NJ_SIMD; break;
                case 0x62: setreg(s, rd, vmul_b8(a, b)); stats.cls_simd++; e += NJ_SIMD; break;
                case 0x63: setreg(s, rd, vmax_u8(a, b)); stats.cls_simd++; e += NJ_SIMD; break;
                case 0x64: setreg(s, rd, vmin_u8(a, b)); stats.cls_simd++; e += NJ_SIMD; break;
                case 0x65: setreg(s, rd, vadd_h4(a, b)); stats.cls_simd++; e += NJ_SIMD; break;
                case 0x66: setreg(s, rd, vsub_h4(a, b)); stats.cls_simd++; e += NJ_SIMD; break;
                case 0x67: setreg(s, rd, vadd_w2(a, b)); stats.cls_simd++; e += NJ_SIMD; break;
                case 0x68: setreg(s, rd, vsub_w2(a, b)); stats.cls_simd++; e += NJ_SIMD; break;
                case 0x69: {
                    const uint32_t c = crc32c_byte(static_cast<uint32_t>(a), static_cast<uint8_t>(b & 0xFF));
                    setreg(s, rd, static_cast<uint64_t>(c));
                    stats.cls_crc++; e += NJ_CRC;
                    break;
                }
                case 0x6A: {
                    uint32_t c = static_cast<uint32_t>(a);
                    for (int i = 0; i < 4; ++i) c = crc32c_byte(c, static_cast<uint8_t>((b >> (8 * i)) & 0xFF));
                    setreg(s, rd, static_cast<uint64_t>(c));
                    stats.cls_crc++; e += NJ_CRC;
                    break;
                }
                default:
                    trap_now(2, 0, false);
                    break;
            }
        }

        if (ok) {
            s.pc = next_pc;
            s.insns++;
            stats.retired++;
            stats.dyn_energy_nj += e;
            mtime += 1;
        } else {
            mtime += 1;
        }
    }

    // ---------------- Main run loop ----------------
    void run() {
        while (!finished && mtime < max_cycles) {
            bool ran = false;
            for (int attempt = 0; attempt < num_strands && !finished; ++attempt) {
                const int idx = static_cast<int>(next_strand);
                next_strand = static_cast<uint64_t>((next_strand + 1) % static_cast<uint64_t>(num_strands));
                Strand& s = st[idx];
                bool wakeable = !s.waiting || (mtime >= s.mtimecmp);
                if (!wakeable) continue;
                ran = true;
                step_strand(idx);
                break;
            }
            if (finished) break;
            if (ran) continue;

            // All strands are waiting. Fast-forward to the earliest wake deadline.
            uint64_t next_deadline = std::numeric_limits<uint64_t>::max();
            for (int i = 0; i < num_strands; ++i) {
                if (st[i].waiting && st[i].mtimecmp != std::numeric_limits<uint64_t>::max()) {
                    next_deadline = std::min(next_deadline, st[i].mtimecmp);
                }
            }
            if (next_deadline == std::numeric_limits<uint64_t>::max()) {
                stop_reason = "deadlock: all strands waiting with no wake event";
                exit_code = 3;
                finished = true;
                break;
            }
            if (next_deadline <= mtime) {
                // Should not happen, but avoid a spin if a deadline is already due.
                for (int i = 0; i < num_strands; ++i) {
                    if (st[i].waiting && mtime >= st[i].mtimecmp) st[i].waiting = false;
                }
                continue;
            }
            uint64_t delta = next_deadline - mtime;
            if (mtime + delta >= max_cycles) {
                delta = max_cycles - mtime;
                if (delta == 0) break;
            }
            stats.idle_cycles += delta;
            stats.dyn_energy_nj += NJ_WFI_IDLE_CYCLE * static_cast<double>(delta);
            mtime += delta;
        }
        if (!finished) {
            stop_reason = "max-cycles";
            exit_code = 124;
            finished = true;
        }
        if (!quiet) std::fflush(stdout);
    }

    // ---------------- JSON ----------------
    static std::string json_escape(const std::string& s) {
        std::string o;
        o.reserve(s.size() + 16);
        for (unsigned char c : s) {
            switch (c) {
                case '"': o += "\\\""; break;
                case '\\': o += "\\\\"; break;
                case '\n': o += "\\n"; break;
                case '\r': o += "\\r"; break;
                case '\t': o += "\\t"; break;
                default:
                    if (c < 0x20 || c >= 0x7F) {
                        char buf[8];
                        std::snprintf(buf, sizeof buf, "\\u%04x", c);
                        o += buf;
                    } else o.push_back(static_cast<char>(c));
            }
        }
        return o;
    }

    std::string stats_json() const {
        const double seconds = static_cast<double>(mtime) / CLOCK_HZ;
        const double total_nj = stats.dyn_energy_nj + static_energy_nj(mtime);
        const double dyn_uj = stats.dyn_energy_nj / 1000.0;
        const double total_uj = total_nj / 1000.0;
        const double avg_mw = seconds > 0 ? (total_nj / 1.0e6) / seconds : 0.0;
        const double ipc = mtime > 0 ? static_cast<double>(stats.retired) / static_cast<double>(mtime) : 0.0;
        const unsigned leds = mmio[DEV_GPIO + 0];
        std::ostringstream o;
        o.setf(std::ios::fixed);
        o.precision(6);
        o << "{\n";
        o << "  \"exit_code\": " << exit_code << ",\n";
        o << "  \"stop_reason\": \"" << json_escape(stop_reason) << "\",\n";
        o << "  \"cycles\": " << mtime << ",\n";
        o << "  \"retired\": " << stats.retired << ",\n";
        o << "  \"ipc\": " << ipc << ",\n";
        o << "  \"idle_cycles\": " << stats.idle_cycles << ",\n";
        o << "  \"active_cycles\": " << (mtime - stats.idle_cycles) << ",\n";
        o << "  \"traps\": " << stats.traps << ",\n";
        o << "  \"timer_irqs\": " << stats.timer_irqs << ",\n";
        o << "  \"syscalls\": " << stats.syscalls << ",\n";
        o << "  \"wfi_count\": " << stats.wfi_count << ",\n";
        o << "  \"classes\": {\"alu\": " << stats.cls_alu << ", \"mul\": " << stats.cls_mul
          << ", \"mem\": " << stats.cls_mem << ", \"simd\": " << stats.cls_simd
          << ", \"crc\": " << stats.cls_crc << ", \"branch\": " << stats.cls_branch
          << ", \"atomic\": " << stats.cls_atomic << ", \"system\": " << stats.cls_system << "},\n";
        o << "  \"hints\": {\"auto\": " << stats.hints[0] << ", \"perf\": " << stats.hints[1]
          << ", \"efficient\": " << stats.hints[2] << ", \"other\": " << stats.hints[3]
          << ", \"last\": " << stats.last_hint << "},\n";
        o << "  \"energy\": {\"dynamic_uj\": " << dyn_uj << ", \"total_uj\": " << total_uj
          << ", \"avg_power_mw\": " << avg_mw << ", \"sim_time_ms\": " << (seconds * 1000.0)
          << ", \"clock_hz\": " << static_cast<uint64_t>(CLOCK_HZ) << ", \"static_power_mw\": " << STATIC_POWER_MW
          << ", \"modeled\": true},\n";
        o << "  \"strand_insns\": [" << st[0].insns << ", " << st[1].insns << ", " << st[2].insns << ", " << st[3].insns << "],\n";
        o << "  \"leds\": " << leds << ",\n";
        o << "  \"dvfs_req\": " << static_cast<unsigned>(mmio[DEV_PMU]) << ",\n";
        o << "  \"uart\": \"" << json_escape(uart_log) << "\"\n";
        o << "}\n";
        return o.str();
    }

    void print_stats() const {
        const double seconds = static_cast<double>(mtime) / CLOCK_HZ;
        const double total_nj = stats.dyn_energy_nj + static_energy_nj(mtime);
        const double dyn_uj = stats.dyn_energy_nj / 1000.0;
        const double total_uj = total_nj / 1000.0;
        const double avg_mw = seconds > 0 ? (total_nj / 1.0e6) / seconds : 0.0;
        std::fprintf(stderr, "[t2emu] exit=%d reason=%s cycles=%" PRIu64 " retired=%" PRIu64 " ipc=%.3f active_cycles=%" PRIu64 " idle_cycles=%" PRIu64 "\n",
                     exit_code, stop_reason.c_str(), mtime, stats.retired,
                     mtime ? static_cast<double>(stats.retired) / static_cast<double>(mtime) : 0.0,
                     mtime - stats.idle_cycles, stats.idle_cycles);
        std::fprintf(stderr, "[t2emu] traps=%" PRIu64 " timer_irqs=%" PRIu64 " syscalls=%" PRIu64 " wfi=%" PRIu64 " hints(auto/perf/eff/other)=%" PRIu64 "/%" PRIu64 "/%" PRIu64 "/%" PRIu64 "\n",
                     stats.traps, stats.timer_irqs, stats.syscalls, stats.wfi_count,
                     stats.hints[0], stats.hints[1], stats.hints[2], stats.hints[3]);
        std::fprintf(stderr, "[t2emu] classes: alu=%" PRIu64 " mul=%" PRIu64 " mem=%" PRIu64 " simd=%" PRIu64 " crc=%" PRIu64 " branch=%" PRIu64 " atomic=%" PRIu64 " system=%" PRIu64 "\n",
                     stats.cls_alu, stats.cls_mul, stats.cls_mem, stats.cls_simd, stats.cls_crc, stats.cls_branch, stats.cls_atomic, stats.cls_system);
        std::fprintf(stderr, "[t2emu] energy (analytical model, not measured): dynamic=%.2f uJ total=%.2f uJ avg_power=%.1f mW sim_time=%.4f ms at 1.4 GHz, static=%.0f mW\n",
                     dyn_uj, total_uj, avg_mw, seconds * 1000.0, STATIC_POWER_MW);
        std::fprintf(stderr, "[t2emu] strand_insns=[%" PRIu64 ", %" PRIu64 ", %" PRIu64 ", %" PRIu64 "] leds=0x%02x dvfs_req=%u\n",
                     st[0].insns, st[1].insns, st[2].insns, st[3].insns,
                     static_cast<unsigned>(mmio[DEV_GPIO]), static_cast<unsigned>(mmio[DEV_PMU]));
    }
};

void usage(FILE* f) {
    std::fprintf(f,
        "t2emu - Kestrel T2M / Thingmabob full-system emulator\n"
        "usage: t2emu [options]\n"
        "  --kernel FILE        raw kernel binary loaded at 0x0 (or T2X at its load address)\n"
        "  --bin FILE           alias for --kernel (bare-metal image at 0x0)\n"
        "  --init FILE          initrd bytes copied to 0x%08llx (XNU-T2M expects T2X1)\n"
        "  --strands N          number of hardware strands to start (1..4, default 4)\n"
        "  --max-cycles N       cycle limit (default 20000000)\n"
        "  --trace              trace executed instructions to stderr\n"
        "  --stats              print run statistics to stderr\n"
        "  --stats-json FILE    write statistics and UART log as JSON\n"
        "  --uart-file FILE     write captured UART output to a file\n"
        "  --quiet              do not echo UART output to stdout\n"
        "  -h, --help           show this help\n",
        static_cast<unsigned long long>(INITRD_ADDR));
}

bool parse_u64(const char* s, uint64_t& out) {
    if (!s || !*s) return false;
    char* end = nullptr;
    errno = 0;
    unsigned long long v = std::strtoull(s, &end, 0);
    if (errno != 0 || end == s || *end != '\0') return false;
    out = static_cast<uint64_t>(v);
    return true;
}

} // namespace

int main(int argc, char** argv) {
    std::string kernel_path, init_path, stats_json_path, uart_file_path;
    Machine m;
    bool want_stats = false;

    for (int i = 1; i < argc; ++i) {
        std::string arg = argv[i];
        auto next = [&](const char* what) -> const char* {
            if (i + 1 >= argc) {
                std::fprintf(stderr, "t2emu: %s needs a value\n", what);
                std::exit(2);
            }
            return argv[++i];
        };
        if (arg == "-h" || arg == "--help") { usage(stdout); return 0; }
        else if (arg == "--kernel" || arg == "--bin") kernel_path = next(arg.c_str());
        else if (arg == "--init") init_path = next("--init");
        else if (arg == "--strands") {
            uint64_t v = 0;
            if (!parse_u64(next("--strands"), v) || v < 1 || v > MAX_STRANDS) {
                std::fprintf(stderr, "t2emu: --strands must be 1..%d\n", MAX_STRANDS);
                return 2;
            }
            m.num_strands = static_cast<int>(v);
        }
        else if (arg == "--max-cycles") {
            uint64_t v = 0;
            if (!parse_u64(next("--max-cycles"), v) || v < 1) {
                std::fprintf(stderr, "t2emu: bad --max-cycles value\n");
                return 2;
            }
            m.max_cycles = v;
        }
        else if (arg == "--trace") m.trace = true;
        else if (arg == "--stats") want_stats = true;
        else if (arg == "--stats-json") stats_json_path = next("--stats-json");
        else if (arg == "--uart-file") uart_file_path = next("--uart-file");
        else if (arg == "--quiet") m.quiet = true;
        else {
            std::fprintf(stderr, "t2emu: unknown option '%s'\n", arg.c_str());
            usage(stderr);
            return 2;
        }
    }

    if (kernel_path.empty()) {
        std::fprintf(stderr, "t2emu: need --kernel/--bin (raw image or T2X1 executable); --init only supplies initrd bytes\n");
        usage(stderr);
        return 2;
    }

    if (!kernel_path.empty()) {
        // Peek for T2X magic.
        std::ifstream kf(kernel_path, std::ios::binary);
        if (!kf) {
            std::fprintf(stderr, "t2emu: cannot open kernel '%s'\n", kernel_path.c_str());
            return 2;
        }
        char magic[4] = {0, 0, 0, 0};
        kf.read(magic, 4);
        if (kf.gcount() == 4 && std::memcmp(magic, "T2X1", 4) == 0) {
            uint8_t hdr[32];
            kf.seekg(0, std::ios::beg);
            kf.read(reinterpret_cast<char*>(hdr), 32);
            auto rd32 = [&](int off) -> uint32_t {
                return static_cast<uint32_t>(hdr[off]) | (static_cast<uint32_t>(hdr[off + 1]) << 8) |
                       (static_cast<uint32_t>(hdr[off + 2]) << 16) | (static_cast<uint32_t>(hdr[off + 3]) << 24);
            };
            uint32_t load = rd32(4), entry = rd32(8), size = rd32(12);
            kf.seekg(0, std::ios::beg);
            std::vector<uint8_t> blob((std::istreambuf_iterator<char>(kf)), std::istreambuf_iterator<char>());
            if (blob.size() < 32 || size > blob.size() - 32 || load + size > RAM_SIZE) {
                std::fprintf(stderr, "t2emu: bad T2X kernel '%s'\n", kernel_path.c_str());
                return 2;
            }
            std::memcpy(m.ram.data() + load, blob.data() + 32, size);
            for (int i = 0; i < MAX_STRANDS; ++i) { m.st[i].pc = entry; m.st[i].epc = entry; }
        } else {
            size_t n = 0;
            if (!m.load_file(kernel_path, 0, RAM_SIZE, &n)) {
                std::fprintf(stderr, "t2emu: cannot read kernel '%s'\n", kernel_path.c_str());
                return 2;
            }
            for (int i = 0; i < MAX_STRANDS; ++i) { m.st[i].pc = 0; m.st[i].epc = 0; }
        }
    } else {
        for (int i = 0; i < MAX_STRANDS; ++i) { m.st[i].pc = 0; m.st[i].epc = 0; }
    }

    if (!init_path.empty()) {
        size_t n = 0;
        if (!m.load_file(init_path, INITRD_ADDR, RAM_SIZE - INITRD_ADDR, &n)) {
            std::fprintf(stderr, "t2emu: cannot read init image '%s'\n", init_path.c_str());
            return 2;
        }
    }

    m.run();

    if (want_stats) m.print_stats();
    if (!stats_json_path.empty()) {
        std::ofstream jf(stats_json_path, std::ios::binary);
        if (!jf) {
            std::fprintf(stderr, "t2emu: cannot write stats JSON '%s'\n", stats_json_path.c_str());
            return 2;
        }
        jf << m.stats_json();
    }
    if (!uart_file_path.empty()) {
        std::ofstream uf(uart_file_path, std::ios::binary);
        if (!uf) {
            std::fprintf(stderr, "t2emu: cannot write UART file '%s'\n", uart_file_path.c_str());
            return 2;
        }
        uf.write(m.uart_log.data(), static_cast<std::streamsize>(m.uart_log.size()));
    }

    if (m.exit_code != 0 && m.stop_reason != "finisher" && m.stop_reason.rfind("deadlock", 0) != 0) {
        std::fprintf(stderr, "t2emu: stopped: exit=%d reason=%s cycles=%" PRIu64 "\n", m.exit_code, m.stop_reason.c_str(), m.mtime);
    } else if (m.stop_reason.rfind("deadlock", 0) == 0) {
        std::fprintf(stderr, "t2emu: stopped: %s at cycle %" PRIu64 "\n", m.stop_reason.c_str(), m.mtime);
    }
    return m.exit_code & 0xFF;
}
