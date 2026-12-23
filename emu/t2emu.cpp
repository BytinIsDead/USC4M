// t2emu - full-system emulator for the Kestrel T2M CPU and Thingmabob SoC.
// Implements T2M ISA v2.0: the full SPARC V9 instruction set ("The SPARC
// Architecture Manual, Version 9") plus T2M mobile extensions (packed SIMD
// and CRC32C in IMPDEP1, WFI/hint, MMU/TCB ASRs, energy/tid).
// It is a reference model for the XNU-T2M kernel and bare-metal programs.
// It is an emulator; the RTL prototype lives in rtl/.
//
// SPARC V9 coverage: all integer, privileged, FPU (single/double/quad,
// FPop1/FPop2, FSR/FPRS, FP loads/stores/branches) and remaining V9
// instructions (BPr, MOVr, MULScc, TADDcc/TSUBcc and TV variants, LDD/STD,
// SIR, ILLTRAP, ...). Not implemented on purpose: VIS, IMPDEP2 (traps
// illegal_instruction), the V9 MMU is replaced by the T2M Micro-MMU, RED_state
// is simplified (SIR vectors to RSTVaddr+0x80), and error_state (any trap with
// TL = MAXTL) halts with exit code 5.
#include <algorithm>
#include <cerrno>
#include <cfenv>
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
constexpr double NJ_FP = 0.20;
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

// ---------------- SPARC V9 architectural constants ----------------
constexpr int NWINDOWS = 8;
constexpr int MAXTL = 2;

// PSTATE bits (SPARC V9 Figure 17).
constexpr uint64_t PSTATE_AG = 0x001;
constexpr uint64_t PSTATE_IE = 0x002;
constexpr uint64_t PSTATE_PRIV = 0x004;
constexpr uint64_t PSTATE_AM = 0x008;
constexpr uint64_t PSTATE_PEF = 0x010;
constexpr uint64_t PSTATE_RED = 0x020;
constexpr uint64_t PSTATE_MM = 0x0C0;
constexpr uint64_t PSTATE_TLE = 0x100;
constexpr uint64_t PSTATE_CLE = 0x200;
constexpr uint64_t PSTATE_PID = 0xC00;
constexpr uint64_t PSTATE_MASK = 0xFFF;

// Trap types (SPARC V9 Table 35 / T2M additions).
constexpr uint32_t TT_INSTR_ACCESS = 0x008;
constexpr uint32_t TT_ILLEGAL = 0x010;
constexpr uint32_t TT_PRIV_OPCODE = 0x011;
constexpr uint32_t TT_FP_DISABLED = 0x020;
constexpr uint32_t TT_FP_IEEE = 0x021;
constexpr uint32_t TT_FP_OTHER = 0x022;
constexpr uint32_t TT_TAG_OVERFLOW = 0x023;
constexpr uint32_t TT_DIV_ZERO = 0x028;
constexpr uint32_t TT_DATA_ACCESS = 0x030;
constexpr uint32_t TT_UNALIGNED = 0x034;
constexpr uint32_t TT_LDDF_UNALIGNED = 0x035;
constexpr uint32_t TT_STDF_UNALIGNED = 0x036;
constexpr uint32_t TT_LDQF_UNALIGNED = 0x038;
constexpr uint32_t TT_STQF_UNALIGNED = 0x039;
constexpr uint32_t TT_PRIV_ACTION = 0x037;
constexpr uint32_t TT_TIMER = 0x04A;
constexpr uint32_t TT_CLEAN_WINDOW = 0x024;
constexpr uint32_t TT_SPILL = 0x080;
constexpr uint32_t TT_FILL = 0x0C0;
constexpr uint32_t TT_SW_TRAP = 0x100;

// T2M ASR indices (16..31).
constexpr int ASR_MMU = 16;
constexpr int ASR_FADDR = 17;
constexpr int ASR_FSTAT = 18;
constexpr int ASR_TID = 19;
constexpr int ASR_ENERGY = 20;
constexpr int ASR_HINT = 21;
constexpr int ASR_KSP = 22;
constexpr int ASR_TCB = 23;

// T2M implementation identity reported in VER (V9 Figure 26):
// manuf[63:48]=0, impl[47:32]=1, mask[31:24]=0, rsv[23:16]=0,
// maxtl[15:8]=MAXTL, rsv[7:5]=0, maxwin[4:0]=NWINDOWS-1.
constexpr uint64_t T2M_VER = (0x0000ULL << 48) | (0x0001ULL << 32) | (0x00ULL << 24) | (0x00ULL << 16) |
                             (static_cast<uint64_t>(MAXTL) << 8) | static_cast<uint64_t>(NWINDOWS - 1);

inline uint64_t sext64(uint64_t v, int bits) {
    const uint64_t m = 1ULL << (bits - 1);
    return (v ^ m) - m;
}
inline int64_t sext(uint64_t v, int bits) {
    return static_cast<int64_t>(sext64(v, bits));
}

// ---------------- Floating-point helpers (SPARC V9 FPU) ----------------
// 64 x 32-bit registers f0..f63. Single precision uses f0..f31; double
// precision uses even/odd pairs f[n], f[n+1] (f[n] = MSW); quad precision
// uses 4-aligned groups f[n]..f[n+3] (f[n] = bits 127:96).
// V9 NaN convention (B.1): quiet NaN = sign 0, exponent all ones, fraction
// MSB set; signaling NaN = quiet bit clear; default NaN = fraction all ones.
constexpr uint32_t S_DEFAULT_NAN = 0x7FFFFFFFu;
constexpr uint64_t D_DEFAULT_NAN = 0x7FFFFFFFFFFFFFFFULL;

struct F128 { uint64_t hi, lo; };
constexpr F128 Q_DEFAULT_NAN = {0x7FFFFFFFFFFFFFFFULL, 0xFFFFFFFFFFFFFFFFULL};

// Exception flags use the FSR.cexc bit positions: NXC=1, DZC=2, UFC=4, OFC=8, NVC=16.
constexpr int FP_NXC = 1, FP_DZC = 2, FP_UFC = 4, FP_OFC = 8, FP_NVC = 16;

inline bool s_is_nan(uint32_t b) { return (b & 0x7F800000u) == 0x7F800000u && (b & 0x7FFFFFu) != 0; }
inline bool s_is_snan(uint32_t b) { return s_is_nan(b) && (b & 0x00400000u) == 0; }
inline uint32_t s_quiet(uint32_t b) { return b | 0x00400000u; }
inline bool s_is_subnormal(uint32_t b) { return (b & 0x7F800000u) == 0 && (b & 0x7FFFFFu) != 0; }
inline bool d_is_nan(uint64_t b) { return (b & 0x7FF0000000000000ULL) == 0x7FF0000000000000ULL && (b & 0xFFFFFFFFFFFFFULL) != 0; }
inline bool d_is_snan(uint64_t b) { return d_is_nan(b) && (b & 0x0008000000000000ULL) == 0; }
inline uint64_t d_quiet(uint64_t b) { return b | 0x0008000000000000ULL; }
inline bool d_is_subnormal(uint64_t b) { return (b & 0x7FF0000000000000ULL) == 0 && (b & 0xFFFFFFFFFFFFFULL) != 0; }
inline bool q_is_nan(F128 v) { return ((v.hi >> 48) & 0x7FFF) == 0x7FFF && ((v.hi & 0x0000FFFFFFFFFFFFULL) | v.lo) != 0; }
inline bool q_is_snan(F128 v) { return q_is_nan(v) && (v.hi & 0x0000800000000000ULL) == 0; }
inline F128 q_quiet(F128 v) { v.hi |= 0x0000800000000000ULL; return v; }
inline uint32_t f32_bits(float f) { uint32_t b; std::memcpy(&b, &f, 4); return b; }
inline float bits_f32(uint32_t b) { float f; std::memcpy(&f, &b, 4); return f; }
inline uint64_t f64_bits(double d) { uint64_t b; std::memcpy(&b, &d, 8); return b; }
inline double bits_f64(uint64_t b) { double d; std::memcpy(&d, &b, 8); return d; }

// Host rounding-mode guard: maps FSR.RD (0 RN, 1 RZ, 2 +inf, 3 -inf) to the
// host rounding mode and collects host exception flags.
struct FeGuard {
    int old_rm;
    explicit FeGuard(int rd) {
        old_rm = std::fegetround();
        static const int modes[4] = {FE_TONEAREST, FE_TOWARDZERO, FE_UPWARD, FE_DOWNWARD};
        std::fesetround(modes[rd & 3]);
        std::feclearexcept(FE_ALL_EXCEPT);
    }
    ~FeGuard() { std::fesetround(old_rm); std::feclearexcept(FE_ALL_EXCEPT); }
    static int flags() {
        const int e = std::fetestexcept(FE_ALL_EXCEPT);
        int c = 0;
        if (e & FE_INVALID) c |= FP_NVC;
        if (e & FE_DIVBYZERO) c |= FP_DZC;
        if (e & FE_OVERFLOW) c |= FP_OFC;
        if (e & FE_UNDERFLOW) c |= FP_UFC;
        if (e & FE_INEXACT) c |= FP_NXC;
        return c;
    }
};

// Unpacked quad-precision value: value = (-1)^sign * S * 2^(E-112) for
// finite nonzero operands (S is a 113-bit normalized significand).
struct QNum { int cls; int sign; int E; unsigned __int128 S; }; // cls: 0 zero, 1 finite, 2 inf, 3 nan
static QNum q_unpack(F128 v) {
    const int sign = static_cast<int>(v.hi >> 63);
    const int e = static_cast<int>((v.hi >> 48) & 0x7FFF);
    const unsigned __int128 frac =
        (static_cast<unsigned __int128>(v.hi & 0x0000FFFFFFFFFFFFULL) << 64) | v.lo;
    if (e == 0x7FFF) {
        if (frac != 0) return QNum{3, sign, 0, 0};
        return QNum{2, sign, 0, 0};
    }
    if (e == 0 && frac == 0) return QNum{0, sign, 0, 0};
    unsigned __int128 S = frac;
    int E = e - 16383;
    if (e == 0) {
        E = -16382;
        while ((S & (static_cast<unsigned __int128>(1) << 112)) == 0) { S <<= 1; E--; }
    } else {
        S |= static_cast<unsigned __int128>(1) << 112;
    }
    return QNum{1, sign, E, S};
}

// Generic IEEE round-and-pack for a p-bit significand (p = 24, 53 or 113).
// Input: sign, E = floor(log2(exact value)), S = 128-bit normalized
// significand with bit 127 set (exact value = S * 2^(E-127) plus a tiny
// positive sticky amount when 'sticky' is true). Returns raw bits in .lo
// for single/double, or in .hi/.lo for quad.
static F128 fp_round_pack(int sign, int E, unsigned __int128 S, bool sticky, int rm,
                          int p, int emin, int emax, int bias, bool ufm, int& cexc) {
    const int shift = 128 - p;
    auto encode = [&](int ef, unsigned __int128 fr) -> F128 {
        if (p == 113) {
            F128 r;
            r.hi = (static_cast<uint64_t>(sign) << 63) | (static_cast<uint64_t>(ef) << 48) |
                   static_cast<uint64_t>(fr >> 64);
            r.lo = static_cast<uint64_t>(fr);
            return r;
        }
        const uint64_t bits = (static_cast<uint64_t>(sign) << (p == 24 ? 31 : 63)) |
                              (static_cast<uint64_t>(ef) << (p - 1)) | static_cast<uint64_t>(fr);
        return F128{0, bits};
    };
    const unsigned __int128 fracmask = (static_cast<unsigned __int128>(1) << (p - 1)) - 1;
    auto round_inc = [&](bool guard, bool rest, unsigned lsb) -> bool {
        if (rm == 0) return guard && (rest || lsb != 0);
        if (rm == 1) return false;
        if (rm == 2) return (guard || rest) && !sign;
        return (guard || rest) && sign != 0;
    };

    if (E < emin) {
        // Subnormal or zero result: shift the significand to subnormal ulp.
        const int sh = emin - E;
        const int rsh = shift + sh;
        unsigned __int128 keep = 0;
        bool guard = false, rest = sticky;
        if (rsh < 128) {
            keep = S >> rsh;
            guard = ((S >> (rsh - 1)) & 1) != 0;
            if (rsh > 1) rest = rest || (S & ((static_cast<unsigned __int128>(1) << (rsh - 1)) - 1)) != 0;
        } else if (rsh == 128) {
            guard = ((S >> 127) & 1) != 0;
            rest = rest || (S & ((static_cast<unsigned __int128>(1) << 127) - 1)) != 0;
        } else {
            rest = true;
        }
        const bool inx = guard || rest;
        if (round_inc(guard, rest, static_cast<unsigned>(keep & 1))) keep++;
        if (keep == (static_cast<unsigned __int128>(1) << (p - 1))) {
            // Rounded up to the smallest normal number: not tiny after rounding.
            if (inx) cexc |= FP_NXC;
            return encode(1, 0);
        }
        if (inx) cexc |= FP_NXC | FP_UFC;
        else if (ufm) cexc |= FP_UFC;
        return encode(0, keep);
    }

    unsigned __int128 keep = S >> shift;
    const bool guard = ((S >> (shift - 1)) & 1) != 0;
    const bool rest = sticky || (S & ((static_cast<unsigned __int128>(1) << (shift - 1)) - 1)) != 0;
    const bool inx = guard || rest;
    if (round_inc(guard, rest, static_cast<unsigned>(keep & 1))) {
        keep++;
        if (keep == (static_cast<unsigned __int128>(1) << p)) { keep >>= 1; E++; }
    }
    if (E > emax) {
        cexc |= FP_OFC | FP_NXC;
        const bool to_inf = (rm == 0) || (rm == 2 && !sign) || (rm == 3 && sign != 0);
        if (to_inf) return encode(2 * bias + 1, 0);
        return encode(2 * bias, fracmask);
    }
    if (inx) cexc |= FP_NXC;
    return encode(E + bias, keep & fracmask);
}

// Exact conversions to quad (operands may be finite, zero or infinity).
static F128 d_to_q_exact(uint64_t b, int& cexc) {
    const int sign = static_cast<int>(b >> 63);
    const int e = static_cast<int>((b >> 52) & 0x7FF);
    uint64_t frac = b & 0xFFFFFFFFFFFFFULL;
    if (e == 0x7FF) return F128{(static_cast<uint64_t>(sign) << 63) | (0x7FFFULL << 48), 0};
    if (e == 0 && frac == 0) return F128{static_cast<uint64_t>(sign) << 63, 0};
    int E;
    if (e == 0) { E = -1022; while ((frac & (1ULL << 52)) == 0) { frac <<= 1; E--; } }
    else { frac |= 1ULL << 52; E = e - 1023; }
    const unsigned __int128 S = static_cast<unsigned __int128>(frac) << 75;
    return fp_round_pack(sign, E, S, false, 0, 113, -16382, 16383, 16383, false, cexc);
}
static F128 f_to_q_exact(uint32_t b, int& cexc) {
    const int sign = static_cast<int>(b >> 31);
    const int e = static_cast<int>((b >> 23) & 0xFF);
    uint32_t frac = b & 0x7FFFFFu;
    if (e == 0xFF) return F128{(static_cast<uint64_t>(sign) << 63) | (0x7FFFULL << 48), 0};
    if (e == 0 && frac == 0) return F128{static_cast<uint64_t>(sign) << 63, 0};
    int E;
    if (e == 0) { E = -126; while ((frac & (1u << 23)) == 0) { frac <<= 1; E--; } }
    else { frac |= 1u << 23; E = e - 127; }
    const unsigned __int128 S = static_cast<unsigned __int128>(frac) << 104;
    return fp_round_pack(sign, E, S, false, 0, 113, -16382, 16383, 16383, false, cexc);
}
static F128 i64_to_q_exact(int64_t v, int& cexc) {
    if (v == 0) return F128{0, 0};
    const int sign = v < 0 ? 1 : 0;
    const uint64_t mag = sign ? (0ULL - static_cast<uint64_t>(v)) : static_cast<uint64_t>(v);
    const int k = 63 - __builtin_clzll(mag);
    const unsigned __int128 S = static_cast<unsigned __int128>(mag) << (127 - k);
    return fp_round_pack(sign, k, S, false, 0, 113, -16382, 16383, 16383, false, cexc);
}
// Quad to double/single (quad must not be NaN).
static uint64_t q_to_d(F128 v, int rm, bool ufm, int& cexc) {
    const QNum u = q_unpack(v);
    if (u.cls == 2) return (static_cast<uint64_t>(u.sign) << 63) | 0x7FF0000000000000ULL;
    if (u.cls == 0) return static_cast<uint64_t>(u.sign) << 63;
    return fp_round_pack(u.sign, u.E, u.S << 15, false, rm, 53, -1022, 1023, 1023, ufm, cexc).lo;
}
static uint32_t q_to_f(F128 v, int rm, bool ufm, int& cexc) {
    const QNum u = q_unpack(v);
    if (u.cls == 2) return (static_cast<uint32_t>(u.sign) << 31) | 0x7F800000u;
    if (u.cls == 0) return static_cast<uint32_t>(u.sign) << 31;
    return static_cast<uint32_t>(fp_round_pack(u.sign, u.E, u.S << 15, false, rm, 24, -126, 127, 127, ufm, cexc).lo);
}
// Quad to signed integer of 32 or 64 bits, round toward zero (V9 B.5).
static uint64_t q_to_int(F128 v, int bits, bool& invalid, bool& inexact) {
    invalid = false;
    inexact = false;
    const QNum u = q_unpack(v);
    if (u.cls == 3 || u.cls == 2) { invalid = true; return 0; }
    if (u.cls == 0) return 0;
    const bool neg = u.sign != 0;
    const int E = u.E;
    unsigned __int128 mag = 0;
    bool fr = false;
    if (E >= 0) {
        if (E <= 112) {
            mag = u.S >> (112 - E);
            fr = (u.S & ((static_cast<unsigned __int128>(1) << (112 - E)) - 1)) != 0;
        } else {
            invalid = true;
        }
    } else {
        fr = true; // nonzero magnitude below 1
    }
    if (!invalid) {
        // Invalid if value >= 2^(bits-1) (sign 0) or value >= 2^(bits-1)+1 (sign 1).
        const int top = bits - 1;
        const unsigned __int128 s1 =
            (static_cast<unsigned __int128>(1) << 112) | (static_cast<unsigned __int128>(1) << (112 - top));
        const bool ge_2t = (E >= top);
        const bool ge_2tp1 = (E > top) || (E == top && u.S >= s1);
        if (neg ? ge_2tp1 : ge_2t) invalid = true;
    }
    if (invalid) {
        inexact = false;
        if (neg) return bits == 64 ? 0x8000000000000000ULL : 0x80000000ULL;
        return bits == 64 ? 0x7FFFFFFFFFFFFFFFULL : 0x7FFFFFFFULL;
    }
    inexact = fr;
    uint64_t res = static_cast<uint64_t>(mag);
    if (neg) res = 0ULL - res;
    if (bits == 32) res &= 0xFFFFFFFFULL;
    return res;
}

// NaN transformation for F[sdq]TO[sdq] (V9 B.2.1): the most significant
// fraction bits are copied, low bits are zero-filled, the quiet bit is set,
// and the sign is copied. frac112 = source fraction left-aligned to 112 bits.
static F128 nan_transform(int df, int sign, unsigned __int128 frac112) {
    if (df == 1) {
        const uint32_t f = static_cast<uint32_t>(frac112 >> 89) | 0x00400000u;
        return F128{0, (static_cast<uint64_t>(sign) << 31) | 0x7F800000ULL | (f & 0x7FFFFFu)};
    }
    if (df == 2) {
        const uint64_t f = static_cast<uint64_t>(frac112 >> 60) | 0x0008000000000000ULL;
        return F128{0, (static_cast<uint64_t>(sign) << 63) | 0x7FF0000000000000ULL | (f & 0xFFFFFFFFFFFFFULL)};
    }
    unsigned __int128 f = frac112 | (static_cast<unsigned __int128>(1) << 111);
    return F128{(static_cast<uint64_t>(sign) << 63) | (0x7FFFULL << 48) | static_cast<uint64_t>(f >> 64),
                static_cast<uint64_t>(f)};
}

// Soft binary128 arithmetic (quad). Operands passed here are never NaN.
static F128 q_pack128(int sign, int E, unsigned __int128 S, bool sticky, int rm, bool ufm, int& cexc) {
    return fp_round_pack(sign, E, S, sticky, rm, 113, -16382, 16383, 16383, ufm, cexc);
}
static F128 q_zero(int sign) { return F128{static_cast<uint64_t>(sign) << 63, 0}; }
static F128 q_inf(int sign) { return F128{(static_cast<uint64_t>(sign) << 63) | (0x7FFFULL << 48), 0}; }

static F128 q_addsub(F128 a, F128 b, bool sub, int rm, bool ufm, int& cexc) {
    const F128 bf = sub ? F128{b.hi ^ (1ULL << 63), b.lo} : b;
    QNum A = q_unpack(a), B = q_unpack(bf);
    if (A.cls == 2 || B.cls == 2) {
        if (A.cls == 2 && B.cls == 2 && A.sign != B.sign) { cexc |= FP_NVC; return Q_DEFAULT_NAN; }
        return q_inf(A.cls == 2 ? A.sign : B.sign);
    }
    if (A.cls == 0 && B.cls == 0) {
        const int sign = (A.sign == B.sign) ? A.sign : (rm == 3 ? 1 : 0);
        return q_zero(sign);
    }
    if (A.cls == 0) return bf;
    if (B.cls == 0) return a;
    if (A.E < B.E || (A.E == B.E && A.S < B.S)) std::swap(A, B);
    unsigned __int128 aa = A.S << 15, bb = B.S << 15;
    const int d = A.E - B.E;
    bool sticky = false;
    if (d >= 128) { bb = 0; sticky = true; }
    else if (d > 0) {
        if ((bb & ((static_cast<unsigned __int128>(1) << d) - 1)) != 0) sticky = true;
        bb >>= d;
    }
    if (A.sign == B.sign) {
        unsigned __int128 sum = aa + bb;
        int E = A.E;
        if (sum < aa) { // carry out: keep it as the new MSB after the 1-bit shift
            sticky = sticky || (sum & 1) != 0;
            sum = (sum >> 1) | (static_cast<unsigned __int128>(1) << 127);
            E++;
        }
        return q_pack128(A.sign, E, sum, sticky, rm, ufm, cexc);
    }
    unsigned __int128 diff = aa - bb - (sticky ? 1 : 0);
    if (diff == 0 && !sticky) return q_zero(rm == 3 ? 1 : 0);
    int E = A.E;
    while ((diff >> 127) == 0) { diff <<= 1; E--; }
    return q_pack128(A.sign, E, diff, sticky, rm, ufm, cexc);
}

static F128 q_mul(F128 a, F128 b, int rm, bool ufm, int& cexc) {
    const QNum A = q_unpack(a), B = q_unpack(b);
    const int sign = A.sign ^ B.sign;
    if (A.cls == 2 || B.cls == 2) {
        if (A.cls == 0 || B.cls == 0) { cexc |= FP_NVC; return Q_DEFAULT_NAN; }
        return q_inf(sign);
    }
    if (A.cls == 0 || B.cls == 0) return q_zero(sign);
    const unsigned __int128 x = A.S << 15, y = B.S << 15;
    const uint64_t xh = static_cast<uint64_t>(x >> 64), xl = static_cast<uint64_t>(x);
    const uint64_t yh = static_cast<uint64_t>(y >> 64), yl = static_cast<uint64_t>(y);
    const unsigned __int128 p00 = static_cast<unsigned __int128>(xl) * yl;
    const unsigned __int128 p01 = static_cast<unsigned __int128>(xl) * yh;
    const unsigned __int128 p10 = static_cast<unsigned __int128>(xh) * yl;
    const unsigned __int128 p11 = static_cast<unsigned __int128>(xh) * yh;
    const unsigned __int128 mid = (p00 >> 64) + static_cast<uint64_t>(p01) + static_cast<uint64_t>(p10);
    const uint64_t plo = static_cast<uint64_t>(p00);
    const uint64_t pmid = static_cast<uint64_t>(mid);
    const unsigned __int128 phi = p11 + (p01 >> 64) + (p10 >> 64) + (mid >> 64);
    unsigned __int128 top;
    bool sticky;
    int E;
    if ((phi >> 127) != 0) {
        top = phi;
        sticky = pmid != 0 || plo != 0;
        E = A.E + B.E + 1;
    } else {
        top = (phi << 1) | (pmid >> 63);
        sticky = (pmid & 0x7FFFFFFFFFFFFFFFULL) != 0 || plo != 0;
        E = A.E + B.E;
    }
    return q_pack128(sign, E, top, sticky, rm, ufm, cexc);
}

static F128 q_div(F128 a, F128 b, int rm, bool ufm, int& cexc) {
    const QNum A = q_unpack(a), B = q_unpack(b);
    const int sign = A.sign ^ B.sign;
    if (A.cls == 2 && B.cls == 2) { cexc |= FP_NVC; return Q_DEFAULT_NAN; }
    if (A.cls == 2) return q_inf(sign);
    if (B.cls == 2) return q_zero(sign);
    if (B.cls == 0) {
        if (A.cls == 0) { cexc |= FP_NVC; return Q_DEFAULT_NAN; }
        cexc |= FP_DZC;
        return q_inf(sign);
    }
    if (A.cls == 0) return q_zero(sign);
    unsigned __int128 num = A.S;
    int E = A.E - B.E;
    if (num < B.S) { num <<= 1; E--; }
    unsigned __int128 q = 0, rem = num;
    for (int i = 0; i < 128; ++i) {
        q <<= 1;
        if (rem >= B.S) { rem -= B.S; q |= 1; }
        rem <<= 1;
    }
    return q_pack128(sign, E, q, rem != 0, rm, ufm, cexc);
}

static F128 q_sqrt_pos(F128 a, int rm, bool ufm, int& cexc) {
    // Operand is non-NaN, non-negative.
    const QNum A = q_unpack(a);
    if (A.cls == 0) return q_zero(A.sign);
    if (A.sign) { cexc |= FP_NVC; return Q_DEFAULT_NAN; }
    if (A.cls == 2) return q_inf(0);
    unsigned __int128 A2;
    int k;
    if (A.E & 1) { A2 = A.S << 1; k = (A.E - 1) / 2; }
    else { A2 = A.S; k = A.E / 2; }
    // Compute floor(sqrt(A2 << 142)) as a 128-bit value with remainder.
    struct U256 {
        unsigned __int128 hi, lo;
        bool ge(const U256& o) const { return hi != o.hi ? hi > o.hi : lo >= o.lo; }
        void sub(const U256& o) { const unsigned __int128 br = lo < o.lo ? 1 : 0; lo -= o.lo; hi -= o.hi + br; }
    };
    const unsigned __int128 nhi = A2 << 14; // N = (A2 << 14) << 128
    U256 rem{0, 0}, q{0, 0};
    for (int i = 127; i >= 0; --i) {
        const int bitpos = 2 * i;
        unsigned two = 0;
        for (int b = 1; b >= 0; --b) {
            const int p = bitpos + b;
            unsigned bit = 0;
            if (p >= 128) bit = static_cast<unsigned>((nhi >> (p - 128)) & 1);
            two = (two << 1) | bit;
        }
        rem.hi = (rem.hi << 2) | (rem.lo >> 126);
        rem.lo = (rem.lo << 2) | two;
        const U256 trial{(q.hi << 2) | (q.lo >> 126), (q.lo << 2) | 1};
        q.hi = (q.hi << 1) | (q.lo >> 127);
        q.lo <<= 1;
        if (rem.ge(trial)) { rem.sub(trial); q.lo |= 1; }
    }
    return q_pack128(0, k, q.lo, rem.hi != 0 || rem.lo != 0, rm, ufm, cexc);
}

// Order non-NaN quad values: 0 equal, 1 less, 2 greater, 3 unordered.
static int q_cmp(F128 a, F128 b) {
    const QNum A = q_unpack(a), B = q_unpack(b);
    if (A.cls == 3 || B.cls == 3) return 3;
    auto rank = [](const QNum& u) -> int {
        if (u.cls == 0) return 0;
        if (u.cls == 2) return u.sign ? -100 : 100;
        return u.sign ? -1 : 1;
    };
    const int ra = rank(A), rb = rank(B);
    if (ra != rb) return ra < rb ? 1 : 2;
    if (ra == 0 || ra == 100 || ra == -100) return 0;
    int m = 0;
    if (A.E != B.E) m = A.E < B.E ? -1 : 1;
    else if (A.S != B.S) m = A.S < B.S ? -1 : 1;
    if (m == 0) return 0;
    if (ra < 0) m = -m;
    return m < 0 ? 1 : 2;
}

enum FpOp { FP_ADD, FP_SUB, FP_MUL, FP_DIV };
static uint32_t fp32_binop(FpOp op, uint32_t ab, uint32_t bb, int rm, bool ufm, int& cexc) {
    const bool an = s_is_nan(ab), bn = s_is_nan(bb);
    if (an || bn) {
        const bool as = s_is_snan(ab), bs = s_is_snan(bb);
        if (as || bs) { cexc |= FP_NVC; return s_quiet(bs ? bb : ab); }
        return bn ? bb : ab;
    }
    float r;
    {
        FeGuard g(rm);
        const float x = bits_f32(ab), y = bits_f32(bb);
        switch (op) {
            case FP_ADD: r = x + y; break;
            case FP_SUB: r = x - y; break;
            case FP_MUL: r = x * y; break;
            default: r = x / y; break;
        }
        cexc |= FeGuard::flags();
    }
    if (std::isnan(r)) return S_DEFAULT_NAN;
    const uint32_t res = f32_bits(r);
    if (ufm && s_is_subnormal(res)) cexc |= FP_UFC;
    return res;
}
static uint64_t fp64_binop(FpOp op, uint64_t ab, uint64_t bb, int rm, bool ufm, int& cexc) {
    const bool an = d_is_nan(ab), bn = d_is_nan(bb);
    if (an || bn) {
        const bool as = d_is_snan(ab), bs = d_is_snan(bb);
        if (as || bs) { cexc |= FP_NVC; return d_quiet(bs ? bb : ab); }
        return bn ? bb : ab;
    }
    double r;
    {
        FeGuard g(rm);
        const double x = bits_f64(ab), y = bits_f64(bb);
        switch (op) {
            case FP_ADD: r = x + y; break;
            case FP_SUB: r = x - y; break;
            case FP_MUL: r = x * y; break;
            default: r = x / y; break;
        }
        cexc |= FeGuard::flags();
    }
    if (std::isnan(r)) return D_DEFAULT_NAN;
    const uint64_t res = f64_bits(r);
    if (ufm && d_is_subnormal(res)) cexc |= FP_UFC;
    return res;
}
static F128 fp128_binop(FpOp op, F128 a, F128 b, int rm, bool ufm, int& cexc) {
    const bool an = q_is_nan(a), bn = q_is_nan(b);
    if (an || bn) {
        const bool as = q_is_snan(a), bs = q_is_snan(b);
        if (as || bs) { cexc |= FP_NVC; return q_quiet(bs ? b : a); }
        return bn ? b : a;
    }
    switch (op) {
        case FP_ADD: return q_addsub(a, b, false, rm, ufm, cexc);
        case FP_SUB: return q_addsub(a, b, true, rm, ufm, cexc);
        case FP_MUL: return q_mul(a, b, rm, ufm, cexc);
        default: return q_div(a, b, rm, ufm, cexc);
    }
}
static uint32_t fp32_sqrt(uint32_t ab, int rm, bool ufm, int& cexc) {
    if (s_is_nan(ab)) { if (s_is_snan(ab)) cexc |= FP_NVC; return s_quiet(ab); }
    float r;
    {
        FeGuard g(rm);
        r = std::sqrt(bits_f32(ab));
        cexc |= FeGuard::flags();
    }
    if (std::isnan(r)) return S_DEFAULT_NAN;
    const uint32_t res = f32_bits(r);
    if (ufm && s_is_subnormal(res)) cexc |= FP_UFC;
    return res;
}
static uint64_t fp64_sqrt(uint64_t ab, int rm, bool ufm, int& cexc) {
    if (d_is_nan(ab)) { if (d_is_snan(ab)) cexc |= FP_NVC; return d_quiet(ab); }
    double r;
    {
        FeGuard g(rm);
        r = std::sqrt(bits_f64(ab));
        cexc |= FeGuard::flags();
    }
    if (std::isnan(r)) return D_DEFAULT_NAN;
    const uint64_t res = f64_bits(r);
    if (ufm && d_is_subnormal(res)) cexc |= FP_UFC;
    return res;
}
static F128 fp128_sqrt(F128 a, int rm, bool ufm, int& cexc) {
    if (q_is_nan(a)) { if (q_is_snan(a)) cexc |= FP_NVC; return q_quiet(a); }
    return q_sqrt_pos(a, rm, ufm, cexc);
}

const char* const STATE_REG_NAMES[32] = {
    "%y", "%res1", "%ccr", "%asi", "%tick", "%pc", "%fprs", "%res7",
    "%res8", "%res9", "%res10", "%res11", "%res12", "%res13", "%res14", "%res15",
    "%asr16", "%asr17", "%asr18", "%asr19", "%asr20", "%asr21", "%asr22", "%asr23",
    "%asr24", "%asr25", "%asr26", "%asr27", "%asr28", "%asr29", "%asr30", "%asr31",
};

struct Strand {
    // Register file: globals (normal/alternate), NWINDOWS windows of 8 locals
    // and 8 outs. In-registers of window w are the outs of window w-1.
    uint64_t g[8]{};
    uint64_t alt_g[8]{};
    uint64_t out[NWINDOWS][8]{};
    uint64_t loc[NWINDOWS][8]{};

    // PC/nPC control state (SPARC V9 delayed control transfer).
    uint64_t pc = 0;
    uint64_t npc = 4;

    // Integer unit state registers.
    uint64_t y = 0;
    uint64_t ccr = 0;
    uint64_t asi = 0;
    uint64_t fprs = 0;

    // Floating-point unit state (SPARC V9). FSR resets to ver=1, ftt=0, all
    // exception enables and flags clear; FPRS resets to 0 (FEF=0: FPU off).
    uint32_t fpr[64]{};
    uint64_t fsr = (1ULL << 17);

    // Privileged state.
    uint64_t pstate = PSTATE_PRIV | PSTATE_PEF;  // reset: supervisor, FPU present (PEF=1), big-endian data
    uint64_t tstate = 0;
    uint64_t tpc = 0;
    uint64_t tnpc = 0;
    uint64_t tt = 0;
    uint64_t tba = 0;
    int tl = 0;
    int pil = 0;
    int cwp = 0;
    int cansave = NWINDOWS - 2;
    int canrestore = 0;
    int cleanwin = NWINDOWS - 1;
    int otherwin = 0;
    int wstate = 0;
    uint64_t asr[16]{};             // ASRs 16..31; index = asr - 16

    uint64_t mtimecmp = std::numeric_limits<uint64_t>::max();
    bool waiting = false;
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
    uint64_t cls_branch = 0, cls_atomic = 0, cls_system = 0, cls_fp = 0;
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
        // System information block: SoC ID "THMB" (bytes B,M,H,T -> 0x54484d42 LE), revision 1.0.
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

    // ---------------- Physical memory (little-endian storage) ----------------
    uint32_t ram_read32_le(uint64_t a) const {
        return static_cast<uint32_t>(ram[a]) | (static_cast<uint32_t>(ram[a + 1]) << 8) |
               (static_cast<uint32_t>(ram[a + 2]) << 16) | (static_cast<uint32_t>(ram[a + 3]) << 24);
    }
    uint32_t ram_read32_be(uint64_t a) const {
        return (static_cast<uint32_t>(ram[a]) << 24) | (static_cast<uint32_t>(ram[a + 1]) << 16) |
               (static_cast<uint32_t>(ram[a + 2]) << 8) | static_cast<uint32_t>(ram[a + 3]);
    }
    uint64_t ram_read_val(uint64_t a, int width, bool le) const {
        uint64_t v = 0;
        if (le) {
            for (int i = 0; i < width; ++i) v |= static_cast<uint64_t>(ram[a + i]) << (8 * i);
        } else {
            for (int i = 0; i < width; ++i) v = (v << 8) | static_cast<uint64_t>(ram[a + i]);
        }
        return v;
    }
    void ram_write_val(uint64_t a, int width, uint64_t v, bool le) {
        for (int i = 0; i < width; ++i) {
            const int shift = le ? (8 * i) : (8 * (width - 1 - i));
            ram[a + i] = static_cast<uint8_t>((v >> shift) & 0xFF);
        }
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

    void emit_uart(uint8_t ch) {
        if (uart_log.size() < 4 * 1024 * 1024) uart_log.push_back(static_cast<char>(ch));
        if (!quiet) {
            std::fputc(static_cast<unsigned char>(ch), stdout);
            if (ch == '\n' || ch == '\r') std::fflush(stdout);
        }
    }

    // ---------------- Address translation (T2M Micro-MMU) ----------------
    // s.asr[ASR_MMU-16] bit0 = enable, bits[63:12] = root table (4 MiB pages).
    // PTE: V=1, R=2, W=4, X=8, U=0x10, PFN in bits[31:22]; little-endian in RAM.
    // acc: 0 = read, 1 = write, 2 = execute.
    bool translate(const Strand& s, uint64_t va, int acc, uint64_t& pa, uint32_t& tt) const {
        const uint32_t dtt = (acc == 2) ? TT_INSTR_ACCESS : TT_DATA_ACCESS;
        const uint64_t mmu = s.asr[ASR_MMU - 16];
        if ((mmu & 1ULL) == 0) {
            if (acc == 2) {
                if (va < RAM_SIZE) { pa = va; return true; }
                tt = dtt;
                return false;
            }
            if (va < RAM_SIZE || (va >= MMIO_BASE && va < MMIO_BASE + MMIO_SPAN)) {
                pa = va;
                return true;
            }
            tt = dtt;
            return false;
        }
        if (va >> 32) { tt = dtt; return false; }
        const uint64_t vpn = (va >> 22) & 0x3FFULL;
        const uint64_t root = mmu & ~0xFFFULL;
        const uint64_t pte_addr = root + vpn * 4;
        if (root >= RAM_SIZE || pte_addr + 4 > RAM_SIZE) { tt = dtt; return false; }
        const uint32_t pte = ram_read32_le(pte_addr);
        if ((pte & 1u) == 0) { tt = dtt; return false; }
        bool perm = false;
        if (acc == 0) perm = (pte & 2u) != 0;
        else if (acc == 1) perm = (pte & 4u) != 0;
        else perm = (pte & 8u) != 0;
        if (!perm) { tt = dtt; return false; }
        if ((s.pstate & PSTATE_PRIV) == 0 && (pte & 16u) == 0) { tt = dtt; return false; }
        pa = (static_cast<uint64_t>(pte) & 0xFFC00000ULL) | (va & 0x3FFFFFULL);
        if (acc == 2) {
            if (pa >= RAM_SIZE) { tt = dtt; return false; }
        } else {
            if (!(pa < RAM_SIZE || (pa >= MMIO_BASE && pa < MMIO_BASE + MMIO_SPAN))) {
                tt = dtt;
                return false;
            }
        }
        return true;
    }

    bool data_read(const Strand& s, uint64_t va, int width, bool le, uint64_t& out, uint32_t& tt) {
        if ((va & static_cast<uint64_t>(width - 1)) != 0) { tt = TT_UNALIGNED; return false; }
        uint64_t pa = 0;
        if (!translate(s, va, 0, pa, tt)) return false;
        if (pa < RAM_SIZE) {
            if (static_cast<uint64_t>(width) > RAM_SIZE - pa) { tt = TT_DATA_ACCESS; return false; }
            out = ram_read_val(pa, width, le);
            return true;
        }
        if (pa >= MMIO_BASE && pa + static_cast<uint64_t>(width) <= MMIO_BASE + MMIO_SPAN) {
            const uint64_t off = pa - MMIO_BASE;
            uint64_t v = 0;
            for (int i = 0; i < width; ++i) {
                const uint64_t byte = mmio_read_byte(off + static_cast<uint64_t>(i));
                const int shift = le ? (8 * i) : (8 * (width - 1 - i));
                v |= byte << shift;
            }
            out = v;
            return true;
        }
        tt = TT_DATA_ACCESS;
        return false;
    }

    bool data_write(Strand& s, uint64_t va, int width, uint64_t value, bool le, uint32_t& tt) {
        if ((va & static_cast<uint64_t>(width - 1)) != 0) { tt = TT_UNALIGNED; return false; }
        uint64_t pa = 0;
        if (!translate(s, va, 1, pa, tt)) return false;
        if (pa < RAM_SIZE) {
            if (static_cast<uint64_t>(width) > RAM_SIZE - pa) { tt = TT_DATA_ACCESS; return false; }
            ram_write_val(pa, width, value, le);
            return true;
        }
        if (pa >= MMIO_BASE && pa + static_cast<uint64_t>(width) <= MMIO_BASE + MMIO_SPAN) {
            const uint64_t off = pa - MMIO_BASE;
            // Finisher: any store stops the simulation with exit code = low byte.
            if (off >= DEV_FINISH && off < DEV_FINISH + 8) {
                finished = true;
                exit_code = static_cast<int>(value & 0xFF);
                stop_reason = "finisher";
                return true;
            }
            for (int i = 0; i < width; ++i) {
                const int shift = le ? (8 * i) : (8 * (width - 1 - i));
                mmio_write_byte(off + static_cast<uint64_t>(i), static_cast<uint8_t>((value >> shift) & 0xFF));
            }
            return true;
        }
        tt = TT_DATA_ACCESS;
        return false;
    }

    bool fetch(const Strand& s, uint64_t pc, uint32_t& insn, uint32_t& tt) const {
        if ((pc & 3ULL) != 0) { tt = TT_INSTR_ACCESS; return false; }
        uint64_t pa = 0;
        if (!translate(s, pc, 2, pa, tt)) return false;
        if (pa + 4 > RAM_SIZE) { tt = TT_INSTR_ACCESS; return false; }
        insn = ram_read32_be(pa);
        return true;
    }

    // ---------------- Registers and windows ----------------
    static uint64_t R(const Strand& s, int r) {
        if (r == 0) return 0;
        if (r < 8) return (s.pstate & PSTATE_AG) ? s.alt_g[r] : s.g[r];
        if (r < 16) return s.out[s.cwp][r - 8];
        if (r < 24) return s.loc[s.cwp][r - 16];
        return s.out[(s.cwp + NWINDOWS - 1) % NWINDOWS][r - 24];
    }
    static void W(Strand& s, int r, uint64_t v) {
        if (r == 0) return;
        if (r < 8) {
            if (s.pstate & PSTATE_AG) s.alt_g[r] = v;
            else s.g[r] = v;
        } else if (r < 16) {
            s.out[s.cwp][r - 8] = v;
        } else if (r < 24) {
            s.loc[s.cwp][r - 16] = v;
        } else {
            s.out[(s.cwp + NWINDOWS - 1) % NWINDOWS][r - 24] = v;
        }
    }
    static int norm_cwp(int c) { c %= NWINDOWS; return c < 0 ? c + NWINDOWS : c; }

    // ---------------- Trap entry / return ----------------
    uint64_t pack_tstate(const Strand& s) const {
        return ((s.ccr & 0xFFULL) << 32) | ((s.asi & 0xFFULL) << 24) |
               ((s.pstate & PSTATE_MASK) << 8) | static_cast<uint64_t>(s.cwp & 0x1F);
    }

    void raise_trap(Strand& s, uint32_t tt) {
        if (s.tl >= MAXTL) {
            // V9 7.2: any trap when TL = MAXTL enters error_state (halted).
            finished = true;
            exit_code = 5;
            stop_reason = "error_state: trap with TL = MAXTL";
            return;
        }
        const uint64_t old_pstate = s.pstate;
        const int old_tl = s.tl;
        s.tstate = pack_tstate(s);
        s.tpc = s.pc;
        s.tnpc = s.npc;
        s.tt = tt & 0x1FF;
        s.tl = old_tl + 1;
        // V9 trap entry: AG=1, PRIV=1, IE=0, AM=0, PEF=1 (FPU present), RED=0,
        // MM unchanged, TLE unchanged, CLE <- TLE, PID unchanged.
        uint64_t np = old_pstate & (PSTATE_MM | PSTATE_TLE | PSTATE_PID);
        np |= PSTATE_AG | PSTATE_PRIV | PSTATE_PEF;
        if (old_pstate & PSTATE_TLE) np |= PSTATE_CLE;
        s.pstate = np & PSTATE_MASK;
        // Window traps point CWP at the window the handler must access (6.4.2.4):
        // clean_window: CWP+1; spill (TT 0x080..0x0BF): CWP+CANSAVE+2; fill
        // (TT 0x0C0..0x0FF): CWP-1.
        if (tt == TT_CLEAN_WINDOW) s.cwp = norm_cwp(s.cwp + 1);
        else if ((tt & 0x1C0u) == 0x080u) s.cwp = norm_cwp(s.cwp + s.cansave + 2);
        else if ((tt & 0x1C0u) == 0x0C0u) s.cwp = norm_cwp(s.cwp - 1);
        const uint64_t vec = (s.tba & ~0x7FFFULL) | ((old_tl > 0) ? 0x4000ULL : 0ULL) |
                             (static_cast<uint64_t>(tt & 0x1FF) << 5);
        s.pc = vec;
        s.npc = vec + 4;
        s.waiting = false;
        stats.traps++;
        stats.dyn_energy_nj += NJ_TRAP;
    }

    void trap_from_mmu(Strand& s, uint32_t tt, uint64_t va, int acc) {
        s.asr[ASR_FADDR - 16] = va;
        s.asr[ASR_FSTAT - 16] = 1 | (acc == 1 ? 2 : 0) | (acc == 2 ? 4 : 0);
        raise_trap(s, tt);
    }

    // SIR: software-initiated reset trap (V9 7.6.2.5). Enters RED_state with
    // TT = 0x004 and vectors to RSTVaddr + 0x80 (RSTVaddr = TBA base).
    void raise_sir(Strand& s) {
        const uint64_t old_pstate = s.pstate;
        s.tstate = pack_tstate(s);
        s.tpc = s.pc;
        s.tnpc = s.npc;
        s.tt = 0x004;
        s.tl = s.tl + 1;
        // MM <- TSO (00), AM <- 0, IE <- 0, AG <- 1, PRIV <- 1, RED <- 1,
        // CLE <- TLE, PEF <- 1 (FPU present), PID/TLE unchanged.
        uint64_t np = old_pstate & (PSTATE_TLE | PSTATE_PID);
        np |= PSTATE_AG | PSTATE_PRIV | PSTATE_RED | PSTATE_PEF;
        if (old_pstate & PSTATE_TLE) np |= PSTATE_CLE;
        s.pstate = np & PSTATE_MASK;
        const uint64_t vec = (s.tba & ~0x7FFFULL) | 0x80ULL;
        s.pc = vec;
        s.npc = vec + 4;
        s.waiting = false;
        stats.traps++;
        stats.dyn_energy_nj += NJ_TRAP;
    }

    // DONE/RETRY state restore (checks are done by the caller).
    void restore_tstate(Strand& s) {
        s.ccr = (s.tstate >> 32) & 0xFFULL;
        s.asi = (s.tstate >> 24) & 0xFFULL;
        s.pstate = (s.tstate >> 8) & PSTATE_MASK;
        s.cwp = norm_cwp(static_cast<int>(s.tstate & 0x1F));
        if (s.tl > 0) s.tl--;
    }

    // ---------------- Condition codes ----------------
    static bool cond_true(int cond, uint32_t ccr, int cc) {
        const uint32_t f = (ccr >> (cc * 4)) & 0xF;
        const bool n = (f & 8) != 0, z = (f & 4) != 0, v = (f & 2) != 0, c = (f & 1) != 0;
        switch (cond & 0xF) {
            case 0x0: return false;                 // BN
            case 0x1: return z;                     // BE
            case 0x2: return z || (n != v);         // BLE
            case 0x3: return n != v;                // BL
            case 0x4: return c || z;                // BLEU
            case 0x5: return c;                     // BCS / BLU
            case 0x6: return n;                     // BNEG
            case 0x7: return v;                     // BVS
            case 0x8: return true;                  // BA
            case 0x9: return !z;                    // BNE
            case 0xA: return !(z || (n != v));      // BG
            case 0xB: return !(n != v);             // BGE
            case 0xC: return !(c || z);             // BGU
            case 0xD: return !c;                    // BCC / BGEU
            case 0xE: return !n;                    // BPOS
            case 0xF: return !v;                    // BVC
        }
        return false;
    }

    static void set_cc_logic(Strand& s, uint64_t res) {
        uint32_t ic = 0, xc = 0;
        if (res & 0x80000000ULL) ic |= 8;
        if ((res & 0xFFFFFFFFULL) == 0) ic |= 4;
        if (res >> 63) xc |= 8;
        if (res == 0) xc |= 4;
        s.ccr = (s.ccr & ~0xFFULL) | (static_cast<uint64_t>(xc) << 4) | ic;
    }

    static void set_cc_add(Strand& s, uint64_t a, uint64_t b, int cin, uint64_t res) {
        const uint32_t a32 = static_cast<uint32_t>(a), b32 = static_cast<uint32_t>(b);
        const int64_t s32 = static_cast<int64_t>(static_cast<int32_t>(a32)) +
                            static_cast<int64_t>(static_cast<int32_t>(b32)) + cin;
        const int32_t r32 = static_cast<int32_t>(static_cast<uint32_t>(res));
        uint32_t ic = 0, xc = 0;
        if (r32 < 0) ic |= 8;
        if (r32 == 0) ic |= 4;
        if (s32 != static_cast<int64_t>(r32)) ic |= 2;
        if (static_cast<uint64_t>(a32) + static_cast<uint64_t>(b32) + static_cast<uint64_t>(cin) > 0xFFFFFFFFULL) ic |= 1;
        const __int128 s64 = static_cast<__int128>(static_cast<int64_t>(a)) +
                             static_cast<__int128>(static_cast<int64_t>(b)) + cin;
        if (static_cast<int64_t>(res) < 0) xc |= 8;
        if (res == 0) xc |= 4;
        if (s64 != static_cast<__int128>(static_cast<int64_t>(res))) xc |= 2;
        if (static_cast<unsigned __int128>(a) + static_cast<unsigned __int128>(b) + static_cast<unsigned>(cin) >
            0xFFFFFFFFFFFFFFFFULL) xc |= 1;
        s.ccr = (s.ccr & ~0xFFULL) | (static_cast<uint64_t>(xc) << 4) | ic;
    }

    static void set_cc_sub(Strand& s, uint64_t a, uint64_t b, int cin, uint64_t res) {
        const uint32_t a32 = static_cast<uint32_t>(a), b32 = static_cast<uint32_t>(b);
        const int64_t s32 = static_cast<int64_t>(static_cast<int32_t>(a32)) -
                            static_cast<int64_t>(static_cast<int32_t>(b32)) - cin;
        const int32_t r32 = static_cast<int32_t>(static_cast<uint32_t>(res));
        uint32_t ic = 0, xc = 0;
        if (r32 < 0) ic |= 8;
        if (r32 == 0) ic |= 4;
        if (s32 != static_cast<int64_t>(r32)) ic |= 2;
        if (static_cast<uint64_t>(a32) < static_cast<uint64_t>(b32) + static_cast<uint64_t>(cin)) ic |= 1;
        const __int128 s64 = static_cast<__int128>(static_cast<int64_t>(a)) -
                             static_cast<__int128>(static_cast<int64_t>(b)) - cin;
        if (static_cast<int64_t>(res) < 0) xc |= 8;
        if (res == 0) xc |= 4;
        if (s64 != static_cast<__int128>(static_cast<int64_t>(res))) xc |= 2;
        if (static_cast<unsigned __int128>(a) <
            static_cast<unsigned __int128>(b) + static_cast<unsigned>(cin)) xc |= 1;
        s.ccr = (s.ccr & ~0xFFULL) | (static_cast<uint64_t>(xc) << 4) | ic;
    }

    // ---------------- T2M SIMD / CRC helpers ----------------
    static uint32_t crc32c_byte(uint32_t crc, uint8_t data) {
        crc ^= data;
        for (int i = 0; i < 8; ++i) crc = (crc >> 1) ^ ((crc & 1u) ? 0x82F63B78u : 0u);
        return crc;
    }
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

    // ---------------- State register (RD/WR) and ASR access ----------------
    bool state_read(const Strand& s, int tid, int sel, uint64_t cur_pc, uint64_t& out, uint32_t& tt) const {
        switch (sel) {
            case 0: out = s.y & 0xFFFFFFFFULL; return true;
            case 2: out = s.ccr & 0xFFULL; return true;
            case 3: out = s.asi & 0xFFULL; return true;
            case 4: out = mtime; return true;
            case 5: out = cur_pc; return true;
            case 6: out = s.fprs & 0x7ULL; return true;
            default: break;
        }
        if (sel >= 16 && sel <= 31) {
            if ((s.pstate & PSTATE_PRIV) == 0) { tt = TT_PRIV_OPCODE; return false; }
            switch (sel) {
                case ASR_MMU: case ASR_FADDR: case ASR_FSTAT: case ASR_HINT:
                case ASR_KSP: case ASR_TCB:
                    out = s.asr[sel - 16]; return true;
                case ASR_TID: out = static_cast<uint64_t>(tid); return true;
                case ASR_ENERGY: out = energy_uj(); return true;
                default: out = s.asr[sel - 16]; return true;
            }
        }
        tt = TT_ILLEGAL;
        return false;
    }

    bool state_write(Strand& s, int sel, uint64_t val, uint32_t& tt) {
        switch (sel) {
            case 0: s.y = val & 0xFFFFFFFFULL; return true;
            case 2: s.ccr = val & 0xFFULL; return true;
            case 3: s.asi = val & 0xFFULL; return true;
            case 6: s.fprs = val & 7ULL; return true; // FEF, DU, DL writable (dirty bits cleared by software)
            default: break;
        }
        if (sel >= 16 && sel <= 31) {
            if ((s.pstate & PSTATE_PRIV) == 0) { tt = TT_PRIV_OPCODE; return false; }
            if (sel == ASR_TID || sel == ASR_ENERGY || sel == ASR_FADDR || sel == ASR_FSTAT)
                return true; // read-only
            s.asr[sel - 16] = val;
            if (sel == ASR_HINT) {
                stats.last_hint = val & 0xFFFFFFFFULL;
                if ((val & 0xFFFFFFFFULL) <= 2) stats.hints[val & 3]++;
                else stats.hints[3]++;
            }
            return true;
        }
        tt = TT_ILLEGAL;
        return false;
    }

    bool priv_read(const Strand& s, int sel, uint64_t& out, uint32_t& tt) const {
        if ((s.pstate & PSTATE_PRIV) == 0) { tt = TT_PRIV_OPCODE; return false; }
        switch (sel) {
            case 0: if (s.tl == 0) { tt = TT_ILLEGAL; return false; } out = s.tpc; return true;
            case 1: if (s.tl == 0) { tt = TT_ILLEGAL; return false; } out = s.tnpc; return true;
            case 2: if (s.tl == 0) { tt = TT_ILLEGAL; return false; } out = s.tstate; return true;
            case 3: if (s.tl == 0) { tt = TT_ILLEGAL; return false; } out = s.tt; return true;
            case 4: out = mtime; return true;
            case 5: out = s.tba & ~0x7FFFULL; return true;
            case 6: out = s.pstate & PSTATE_MASK; return true;
            case 7: out = static_cast<uint64_t>(s.tl); return true;
            case 8: out = static_cast<uint64_t>(s.pil); return true;
            case 9: out = static_cast<uint64_t>(s.cwp); return true;
            case 10: out = static_cast<uint64_t>(s.cansave); return true;
            case 11: out = static_cast<uint64_t>(s.canrestore); return true;
            case 12: out = static_cast<uint64_t>(s.cleanwin); return true;
            case 13: out = static_cast<uint64_t>(s.otherwin); return true;
            case 14: out = static_cast<uint64_t>(s.wstate); return true;
            case 16: out = 0; return true; // %gl (global level), not used by T2M
            case 31: out = T2M_VER; return true;
            default: tt = TT_ILLEGAL; return false;
        }
    }

    bool priv_write(Strand& s, int sel, uint64_t val, uint32_t& tt) {
        if ((s.pstate & PSTATE_PRIV) == 0) { tt = TT_PRIV_OPCODE; return false; }
        switch (sel) {
            case 0: if (s.tl == 0) { tt = TT_ILLEGAL; return false; } s.tpc = val; return true;
            case 1: if (s.tl == 0) { tt = TT_ILLEGAL; return false; } s.tnpc = val; return true;
            case 2: if (s.tl == 0) { tt = TT_ILLEGAL; return false; } s.tstate = val; return true;
            case 3: if (s.tl == 0) { tt = TT_ILLEGAL; return false; } s.tt = val & 0x1FF; return true;
            case 4: return true; // TICK is read-only
            case 5: s.tba = val & ~0x7FFFULL; return true;
            case 6: s.pstate = val & PSTATE_MASK; return true;
            case 7:
                if (val > static_cast<uint64_t>(MAXTL)) { tt = TT_ILLEGAL; return false; }
                s.tl = static_cast<int>(val);
                return true;
            case 8: s.pil = static_cast<int>(val & 0xF); return true;
            case 9: s.cwp = static_cast<int>(val & (NWINDOWS - 1)); return true;
            case 10: s.cansave = static_cast<int>(val & 0x1F); return true;
            case 11: s.canrestore = static_cast<int>(val & 0x1F); return true;
            case 12: s.cleanwin = static_cast<int>(val & 0x1F); return true;
            case 13: s.otherwin = static_cast<int>(val & 0x1F); return true;
            case 14: s.wstate = static_cast<int>(val & 0x3F); return true;
            case 16: return true; // %gl ignored
            case 31: return true; // VER read-only
            default: tt = TT_ILLEGAL; return false;
        }
    }

    // ---------------- Floating-point unit (SPARC V9 FPop1/FPop2) ----------------
    static int fdec(int field, int fmt) {
        if (fmt == 1) return field & 31;
        if (fmt == 2) return ((field & 1) << 5) | (field & 0x1E);
        return ((field & 1) << 5) | (field & 0x1C);
    }
    static uint64_t fget_d(const Strand& s, int field) {
        const int r = fdec(field, 2);
        return (static_cast<uint64_t>(s.fpr[r]) << 32) | s.fpr[(r + 1) & 63];
    }
    static void fset_d(Strand& s, int field, uint64_t v) {
        const int r = fdec(field, 2);
        s.fpr[r] = static_cast<uint32_t>(v >> 32);
        s.fpr[(r + 1) & 63] = static_cast<uint32_t>(v);
    }
    static F128 fget_q(const Strand& s, int field) {
        const int r = fdec(field, 3);
        F128 v;
        v.hi = (static_cast<uint64_t>(s.fpr[r]) << 32) | s.fpr[(r + 1) & 63];
        v.lo = (static_cast<uint64_t>(s.fpr[(r + 2) & 63]) << 32) | s.fpr[(r + 3) & 63];
        return v;
    }
    static void fset_q(Strand& s, int field, F128 v) {
        const int r = fdec(field, 3);
        s.fpr[r] = static_cast<uint32_t>(v.hi >> 32);
        s.fpr[(r + 1) & 63] = static_cast<uint32_t>(v.hi);
        s.fpr[(r + 2) & 63] = static_cast<uint32_t>(v.lo >> 32);
        s.fpr[(r + 3) & 63] = static_cast<uint32_t>(v.lo);
    }
    // FPRS.DL (bit 0): f0..f31 written; FPRS.DU (bit 1): f32..f63 written.
    static void fp_dirty(Strand& s, int regnum, int count) {
        for (int k = 0; k < count; ++k) {
            if (((regnum + k) & 63) < 32) s.fprs |= 1;
            else s.fprs |= 2;
        }
    }
    static bool fp_enabled(const Strand& s) { return (s.fprs & 4) != 0 && (s.pstate & PSTATE_PEF) != 0; }
    static int fsr_fcc(const Strand& s, int n) {
        const int sh = (n == 0) ? 10 : (30 + 2 * n);
        return static_cast<int>((s.fsr >> sh) & 3);
    }
    static void fsr_set_fcc(Strand& s, int n, int v) {
        const int sh = (n == 0) ? 10 : (30 + 2 * n);
        s.fsr = (s.fsr & ~(3ULL << sh)) | (static_cast<uint64_t>(v & 3) << sh);
    }
    // Floating-point condition test (V9 Table 36): cond bits select the fcc test.
    static bool fcc_cond_true(int cond, int f) {
        switch (cond & 0xF) {
            case 0x0: return false;                // never
            case 0x1: return f != 0;               // not equal (L, G or U)
            case 0x2: return f == 1 || f == 2;     // less or greater (LG)
            case 0x3: return f == 1 || f == 3;     // unordered or less (UL)
            case 0x4: return f == 1;               // less
            case 0x5: return f == 2 || f == 3;     // unordered or greater (UG)
            case 0x6: return f == 2;               // greater
            case 0x7: return f == 3;               // unordered
            case 0x8: return true;                 // always
            case 0x9: return f == 0;               // equal
            case 0xA: return f == 0 || f == 3;     // unordered or equal (UE)
            case 0xB: return f == 0 || f == 2;     // greater or equal (GE)
            case 0xC: return f != 1;               // unordered or greater or equal (UGE)
            case 0xD: return f == 0 || f == 1;     // less or equal (LE)
            case 0xE: return f != 2;               // unordered or less or equal (ULE)
            case 0xF: return f != 3;               // ordered (O)
        }
        return false;
    }
    // Complete a non-disabled FPop: set FSR.cexc / aexc / ftt and decide
    // whether fp_exception_ieee_754 (TT 0x021) must be raised (V9 Table 28).
    static bool fp_commit(Strand& s, int cexc, uint32_t& tt) {
        const int tem = static_cast<int>((s.fsr >> 23) & 0x1F);
        if (cexc & tem) {
            static const int prio[5] = {FP_NVC, FP_DZC, FP_OFC, FP_UFC, FP_NXC};
            int bit = 0;
            for (int b : prio) if (cexc & b) { bit = b; break; }
            s.fsr = (s.fsr & ~0x1FULL) | static_cast<uint64_t>(bit);
            s.fsr = (s.fsr & ~(7ULL << 14)) | (1ULL << 14); // ftt = IEEE_754_exception
            tt = TT_FP_IEEE;
            return true;
        }
        s.fsr = (s.fsr & ~0x1FULL) | static_cast<uint64_t>(cexc & 0x1F);
        s.fsr |= (static_cast<uint64_t>(cexc & 0x1F) << 5) & 0x3E0; // aexc |= cexc
        s.fsr &= ~(7ULL << 14); // ftt = none
        return false;
    }

    // Execute FPop1 (op3 0x34) or FPop2 (op3 0x35). Returns true when the
    // instruction completes; returns false with tt set when it traps.
    bool exec_fpop(Strand& s, uint32_t w, int op3, uint32_t& tt) {
        if (!fp_enabled(s)) { tt = TT_FP_DISABLED; return false; }
        const int rd = (w >> 25) & 31;
        const int rs1 = (w >> 14) & 31;
        const int rs2 = w & 31;
        const int opf = (w >> 5) & 0x1FF;
        const int rm = static_cast<int>((s.fsr >> 30) & 3);
        const bool ufm = ((s.fsr >> 25) & 1) != 0;
        int cexc = 0;
        auto other = [&](int ftt) {
            s.fsr = (s.fsr & ~(7ULL << 14)) | (static_cast<uint64_t>(ftt) << 14);
            tt = TT_FP_OTHER;
            return false;
        };
        auto commit = [&]() { return !fp_commit(s, cexc, tt); };
        // Quad register fields are misaligned when field bit 1 is set (V9 Table 7).
        auto qbad = [](int field) { return (field & 2) != 0; };
        auto fmov_copy = [&](int dst_field, int src_field, int fmt) {
            if (fmt == 1) {
                const int d = fdec(dst_field, 1), sr = fdec(src_field, 1);
                s.fpr[d] = s.fpr[sr];
                fp_dirty(s, d, 1);
            } else if (fmt == 2) {
                fset_d(s, dst_field, fget_d(s, src_field));
                fp_dirty(s, fdec(dst_field, 2), 2);
            } else {
                fset_q(s, dst_field, fget_q(s, src_field));
                fp_dirty(s, fdec(dst_field, 3), 4);
            }
        };

        if (op3 == 0x35) {
            // ---- FPop2 ----
            // FCMP/FCMPE: opf 0x51..0x53 (FCMP), 0x55..0x57 (FCMPE).
            if (opf == 0x051 || opf == 0x052 || opf == 0x053 ||
                opf == 0x055 || opf == 0x056 || opf == 0x057) {
                const int fmt = opf & 3;
                const bool exc_unordered = (opf & 4) != 0;
                if (fmt == 3 && (qbad(rs1) || qbad(rs2))) return other(6);
                int res;
                if (fmt == 1) {
                    const uint32_t a = s.fpr[fdec(rs1, 1)], b = s.fpr[fdec(rs2, 1)];
                    if (s_is_nan(a) || s_is_nan(b)) {
                        if (s_is_snan(a) || s_is_snan(b) || exc_unordered) cexc |= FP_NVC;
                        res = 3;
                    } else {
                        const float x = bits_f32(a), y = bits_f32(b);
                        res = (x == y) ? 0 : (x < y ? 1 : 2);
                    }
                } else if (fmt == 2) {
                    const uint64_t a = fget_d(s, rs1), b = fget_d(s, rs2);
                    if (d_is_nan(a) || d_is_nan(b)) {
                        if (d_is_snan(a) || d_is_snan(b) || exc_unordered) cexc |= FP_NVC;
                        res = 3;
                    } else {
                        const double x = bits_f64(a), y = bits_f64(b);
                        res = (x == y) ? 0 : (x < y ? 1 : 2);
                    }
                } else {
                    const F128 a = fget_q(s, rs1), b = fget_q(s, rs2);
                    res = q_cmp(a, b);
                    if (res == 3 && (q_is_snan(a) || q_is_snan(b) || exc_unordered)) cexc |= FP_NVC;
                }
                if (fp_commit(s, cexc, tt)) return false;
                fsr_set_fcc(s, rd & 3, res);
                return true;
            }
            const int low3 = opf & 7;
            if (low3 >= 1 && low3 <= 3) {
                // FMOVcc: opf_low = opf[5:0] must be 0000{01,10,11} (opf[5:2]=0);
                // bit 18 must be 0; cond = bits 17:14; opf_cc = opf[8:6].
                if ((opf & 0x38) != 0) return other(3); // reserved opf_low: unimplemented_FPop
                if (((w >> 18) & 1) != 0) { tt = TT_ILLEGAL; return false; }
                const int cond = (w >> 14) & 0xF;
                const int ccsel = (opf >> 6) & 7;
                if (ccsel == 5 || ccsel == 7) return other(3); // opf_cc 5 or 7
                if (low3 == 3 && (qbad(rs2) || qbad(rd))) return other(6);
                bool take = false;
                if (ccsel <= 3) take = fcc_cond_true(cond, fsr_fcc(s, ccsel));
                else if (ccsel == 4) take = cond_true(cond, static_cast<uint32_t>(s.ccr), 0);
                else take = cond_true(cond, static_cast<uint32_t>(s.ccr), 1);
                if (take) fmov_copy(rd, rs2, low3);
                return commit();
            }
            if (low3 >= 5) {
                // FMOVr: opf = {0, rcond[2:0], 0, 0, fmt[2:0]} with fmt = 5/6/7;
                // rs1 is an integer register; rcond 0 and 4 are reserved.
                if ((opf & 0x118) != 0) return other(3); // reserved opf: unimplemented_FPop
                const int rcond = (opf >> 5) & 7;
                if (rcond == 0 || rcond == 4) return other(3);
                if (low3 == 7 && (qbad(rs2) || qbad(rd))) return other(6);
                const int64_t v = static_cast<int64_t>(R(s, rs1));
                bool take = false;
                switch (rcond) {
                    case 1: take = v == 0; break;    // Z
                    case 2: take = v <= 0; break;    // LEZ
                    case 3: take = v < 0; break;     // LZ
                    case 5: take = v != 0; break;    // NZ
                    case 6: take = v > 0; break;     // GZ
                    case 7: take = v >= 0; break;    // GEZ
                }
                if (take) fmov_copy(rd, rs2, low3 & 3);
                return commit();
            }
            return other(3); // reserved FPop2 opf: unimplemented_FPop
        }

        // ---- FPop1 ----
        const int fmt = opf & 3;
        // FMOV, FNEG, FABS (no exceptions).
        if (opf <= 0x00F && fmt != 0) {
            int kind;
            if ((opf >> 2) == 0) kind = 0;
            else if (opf >= 0x005 && opf <= 0x007) kind = 1;
            else if (opf >= 0x009 && opf <= 0x00B) kind = 2;
            else return other(3); // reserved FPop1 opf: unimplemented_FPop
            if (fmt == 3 && (qbad(rs2) || qbad(rd))) return other(6);
            if (kind == 0) {
                fmov_copy(rd, rs2, fmt);
                return commit();
            }
            if (fmt == 1) {
                const int d = fdec(rd, 1);
                uint32_t v = s.fpr[fdec(rs2, 1)];
                v = (kind == 1) ? (v ^ 0x80000000u) : (v & 0x7FFFFFFFu);
                s.fpr[d] = v;
                fp_dirty(s, d, 1);
            } else if (fmt == 2) {
                uint64_t v = fget_d(s, rs2);
                v = (kind == 1) ? (v ^ 0x8000000000000000ULL) : (v & 0x7FFFFFFFFFFFFFFFULL);
                fset_d(s, rd, v);
                fp_dirty(s, fdec(rd, 2), 2);
            } else {
                F128 v = fget_q(s, rs2);
                v.hi = (kind == 1) ? (v.hi ^ 0x8000000000000000ULL) : (v.hi & 0x7FFFFFFFFFFFFFFFULL);
                fset_q(s, rd, v);
                fp_dirty(s, fdec(rd, 3), 4);
            }
            return commit();
        }
        // FADD, FSUB, FMUL, FDIV: opf 0x41..0x4F (format = opf[1:0], 0 reserved).
        if (opf >= 0x040 && opf <= 0x04F && fmt != 0) {
            FpOp op;
            if (opf < 0x044) op = FP_ADD;
            else if (opf < 0x048) op = FP_SUB;
            else if (opf < 0x04C) op = FP_MUL;
            else op = FP_DIV;
            if (fmt == 3 && (qbad(rs1) || qbad(rs2) || qbad(rd))) return other(6);
            if (fmt == 1) {
                const uint32_t r = fp32_binop(op, s.fpr[fdec(rs1, 1)], s.fpr[fdec(rs2, 1)], rm, ufm, cexc);
                if (fp_commit(s, cexc, tt)) return false;
                const int d = fdec(rd, 1);
                s.fpr[d] = r;
                fp_dirty(s, d, 1);
            } else if (fmt == 2) {
                const uint64_t r = fp64_binop(op, fget_d(s, rs1), fget_d(s, rs2), rm, ufm, cexc);
                if (fp_commit(s, cexc, tt)) return false;
                fset_d(s, rd, r);
                fp_dirty(s, fdec(rd, 2), 2);
            } else {
                const F128 r = fp128_binop(op, fget_q(s, rs1), fget_q(s, rs2), rm, ufm, cexc);
                if (fp_commit(s, cexc, tt)) return false;
                fset_q(s, rd, r);
                fp_dirty(s, fdec(rd, 3), 4);
            }
            return true;
        }
        // FSQRT: opf 0x29..0x2B.
        if (opf == 0x029 || opf == 0x02A || opf == 0x02B) {
            if (fmt == 3 && (qbad(rs1) || qbad(rd))) return other(6);
            if (fmt == 1) {
                const uint32_t r = fp32_sqrt(s.fpr[fdec(rs1, 1)], rm, ufm, cexc);
                if (fp_commit(s, cexc, tt)) return false;
                const int d = fdec(rd, 1);
                s.fpr[d] = r;
                fp_dirty(s, d, 1);
            } else if (fmt == 2) {
                const uint64_t r = fp64_sqrt(fget_d(s, rs1), rm, ufm, cexc);
                if (fp_commit(s, cexc, tt)) return false;
                fset_d(s, rd, r);
                fp_dirty(s, fdec(rd, 2), 2);
            } else {
                const F128 r = fp128_sqrt(fget_q(s, rs1), rm, ufm, cexc);
                if (fp_commit(s, cexc, tt)) return false;
                fset_q(s, rd, r);
                fp_dirty(s, fdec(rd, 3), 4);
            }
            return true;
        }
        // FsMULd (0x69) and FdMULq (0x6E): exact widening products.
        if (opf == 0x069) {
            const uint32_t a = s.fpr[fdec(rs1, 1)], b = s.fpr[fdec(rs2, 1)];
            uint64_t res;
            if (s_is_nan(a) || s_is_nan(b)) {
                const bool as = s_is_snan(a), bs = s_is_snan(b);
                if (as || bs) cexc |= FP_NVC;
                const uint32_t nan = (as || bs) ? (bs ? b : a) : (s_is_nan(b) ? b : a);
                res = nan_transform(2, static_cast<int>(nan >> 31),
                                    static_cast<unsigned __int128>(nan & 0x7FFFFFu) << 89).lo;
            } else {
                int dummy = 0;
                const F128 p = fp128_binop(FP_MUL, f_to_q_exact(a, dummy), f_to_q_exact(b, dummy), 0, false, cexc);
                res = q_is_nan(p) ? D_DEFAULT_NAN : q_to_d(p, 0, false, cexc);
            }
            if (fp_commit(s, cexc, tt)) return false;
            fset_d(s, rd, res);
            fp_dirty(s, fdec(rd, 2), 2);
            return true;
        }
        if (opf == 0x06E) {
            if (qbad(rd)) return other(6);
            const uint64_t a = fget_d(s, rs1), b = fget_d(s, rs2);
            if (d_is_nan(a) || d_is_nan(b)) {
                const bool as = d_is_snan(a), bs = d_is_snan(b);
                if (as || bs) cexc |= FP_NVC;
                const uint64_t nan = (as || bs) ? (bs ? b : a) : (d_is_nan(b) ? b : a);
                const F128 r = nan_transform(3, static_cast<int>(nan >> 63),
                                             static_cast<unsigned __int128>(nan & 0xFFFFFFFFFFFFFULL) << 60);
                if (fp_commit(s, cexc, tt)) return false;
                fset_q(s, rd, r);
                fp_dirty(s, fdec(rd, 3), 4);
            } else {
                int dummy = 0;
                const F128 r = fp128_binop(FP_MUL, d_to_q_exact(a, dummy), d_to_q_exact(b, dummy), 0, false, cexc);
                if (fp_commit(s, cexc, tt)) return false;
                fset_q(s, rd, r);
                fp_dirty(s, fdec(rd, 3), 4);
            }
            return true;
        }
        // F[sdq]TOx and F[sdq]TOi (V9 B.5 integer overflow definition).
        if (opf == 0x081 || opf == 0x082 || opf == 0x083 ||
            opf == 0x0D1 || opf == 0x0D2 || opf == 0x0D3) {
            const int sf = opf & 3;
            if (sf == 3 && qbad(rs2)) return other(6);
            const int bits = (opf < 0x0C0) ? 64 : 32;
            bool src_nan = false;
            int sign = 0;
            F128 v{0, 0};
            int dummy = 0;
            if (sf == 1) {
                const uint32_t ab = s.fpr[fdec(rs2, 1)];
                src_nan = s_is_nan(ab);
                sign = static_cast<int>(ab >> 31);
                if (!src_nan) v = f_to_q_exact(ab, dummy);
            } else if (sf == 2) {
                const uint64_t ab = fget_d(s, rs2);
                src_nan = d_is_nan(ab);
                sign = static_cast<int>(ab >> 63);
                if (!src_nan) v = d_to_q_exact(ab, dummy);
            } else {
                v = fget_q(s, rs2);
                src_nan = q_is_nan(v);
                sign = static_cast<int>(v.hi >> 63);
            }
            bool invalid = false, inexact = false;
            uint64_t res;
            if (src_nan) {
                invalid = true;
                res = sign ? (bits == 64 ? 0x8000000000000000ULL : 0x80000000ULL)
                           : (bits == 64 ? 0x7FFFFFFFFFFFFFFFULL : 0x7FFFFFFFULL);
            } else {
                res = q_to_int(v, bits, invalid, inexact);
            }
            cexc = invalid ? FP_NVC : (inexact ? FP_NXC : 0);
            if (fp_commit(s, cexc, tt)) return false;
            if (bits == 64) {
                fset_d(s, rd, res);
                fp_dirty(s, fdec(rd, 2), 2);
            } else {
                const int d = fdec(rd, 1);
                s.fpr[d] = static_cast<uint32_t>(res);
                fp_dirty(s, d, 1);
            }
            return true;
        }
        // FxTOs, FxTOd, FxTOq (0x84/0x88/0x8C) and FiTOs, FiTOd, FiTOq (0xC4/0xC8/0xCC).
        if (opf == 0x084 || opf == 0x088 || opf == 0x08C ||
            opf == 0x0C4 || opf == 0x0C8 || opf == 0x0CC) {
            const bool from64 = opf < 0x0C0;
            int df;
            if (opf == 0x084 || opf == 0x0C4) df = 1;
            else if (opf == 0x088 || opf == 0x0C8) df = 2;
            else df = 3;
            if (df == 3 && qbad(rd)) return other(6);
            int64_t iv;
            if (from64) iv = static_cast<int64_t>(fget_d(s, rs2));
            else iv = static_cast<int64_t>(static_cast<int32_t>(s.fpr[fdec(rs2, 1)]));
            int dummy = 0;
            const F128 qv = i64_to_q_exact(iv, dummy);
            if (df == 3) {
                if (fp_commit(s, cexc, tt)) return false;
                fset_q(s, rd, qv);
                fp_dirty(s, fdec(rd, 3), 4);
            } else if (df == 2) {
                const uint64_t r = q_to_d(qv, rm, ufm, cexc);
                if (fp_commit(s, cexc, tt)) return false;
                fset_d(s, rd, r);
                fp_dirty(s, fdec(rd, 2), 2);
            } else {
                const uint32_t r = q_to_f(qv, rm, ufm, cexc);
                if (fp_commit(s, cexc, tt)) return false;
                const int d = fdec(rd, 1);
                s.fpr[d] = r;
                fp_dirty(s, d, 1);
            }
            return true;
        }
        // FsTOd (0xC9), FsTOq (0xCD), FdTOs (0xC6), FdTOq (0xCE), FqTOs (0xC7), FqTOd (0xCB).
        if (opf == 0x0C6 || opf == 0x0C7 || opf == 0x0C9 ||
            opf == 0x0CB || opf == 0x0CD || opf == 0x0CE) {
            int sf, df;
            switch (opf) {
                case 0x0C9: sf = 1; df = 2; break;
                case 0x0CD: sf = 1; df = 3; break;
                case 0x0C6: sf = 2; df = 1; break;
                case 0x0CE: sf = 2; df = 3; break;
                case 0x0C7: sf = 3; df = 1; break;
                default:    sf = 3; df = 2; break;
            }
            if ((sf == 3 && qbad(rs2)) || (df == 3 && qbad(rd))) return other(6);
            bool src_nan = false, snan = false;
            int sign = 0;
            unsigned __int128 frac112 = 0;
            F128 v{0, 0};
            int dummy = 0;
            if (sf == 1) {
                const uint32_t ab = s.fpr[fdec(rs2, 1)];
                src_nan = s_is_nan(ab); snan = s_is_snan(ab); sign = static_cast<int>(ab >> 31);
                frac112 = static_cast<unsigned __int128>(ab & 0x7FFFFFu) << 89;
                if (!src_nan) v = f_to_q_exact(ab, dummy);
            } else if (sf == 2) {
                const uint64_t ab = fget_d(s, rs2);
                src_nan = d_is_nan(ab); snan = d_is_snan(ab); sign = static_cast<int>(ab >> 63);
                frac112 = static_cast<unsigned __int128>(ab & 0xFFFFFFFFFFFFFULL) << 60;
                if (!src_nan) v = d_to_q_exact(ab, dummy);
            } else {
                v = fget_q(s, rs2);
                src_nan = q_is_nan(v); snan = q_is_snan(v); sign = static_cast<int>(v.hi >> 63);
                frac112 = (static_cast<unsigned __int128>(v.hi & 0x0000FFFFFFFFFFFFULL) << 64) | v.lo;
            }
            F128 r;
            if (src_nan) {
                if (snan) cexc |= FP_NVC;
                r = nan_transform(df, sign, frac112);
            } else if (df == 3) {
                r = v; // widening to quad is exact
            } else if (df == 2) {
                r = F128{0, q_to_d(v, rm, ufm, cexc)};
            } else {
                r = F128{0, q_to_f(v, rm, ufm, cexc)};
            }
            if (fp_commit(s, cexc, tt)) return false;
            if (df == 1) {
                const int d = fdec(rd, 1);
                s.fpr[d] = static_cast<uint32_t>(r.lo);
                fp_dirty(s, d, 1);
            } else if (df == 2) {
                fset_d(s, rd, r.lo);
                fp_dirty(s, fdec(rd, 2), 2);
            } else {
                fset_q(s, rd, r);
                fp_dirty(s, fdec(rd, 3), 4);
            }
            return true;
        }
        return other(3); // reserved FPop1 opf: unimplemented_FPop
    }

    // ---------------- Trace disassembler (best effort) ----------------
    std::string disasm(uint32_t w, uint64_t pc) const {
        char buf[160];
        const int op = (w >> 30) & 3;
        const int rd = (w >> 25) & 31, op3 = (w >> 19) & 63, rs1 = (w >> 14) & 31, rs2 = w & 31;
        auto rn = [](int r) {
            static char b[8][8];
            static int next = 0;
            char* p = b[next & 7];
            next++;
            if (r == 0) return "%g0";
            if (r < 8) std::snprintf(p, 8, "%%g%d", r);
            else if (r < 16) std::snprintf(p, 8, "%%o%d", r - 8);
            else if (r < 24) std::snprintf(p, 8, "%%l%d", r - 16);
            else std::snprintf(p, 8, "%%i%d", r - 24);
            return const_cast<const char*>(p);
        };
        const int64_t imm13 = sext(w & 0x1FFF, 13);
        if (op == 1) {
            std::snprintf(buf, sizeof buf, "call %+lld", static_cast<long long>(pc + (sext(w & 0x3FFFFFFF, 30) << 2)));
            return buf;
        }
        if (op == 0) {
            const int op2 = (w >> 22) & 7;
            if (op2 == 4) std::snprintf(buf, sizeof buf, "sethi 0x%x, %s", w & 0x3FFFFF, rn(rd));
            else if (op2 == 2) std::snprintf(buf, sizeof buf, "b<cond=%d>%s %+lld", (w >> 25) & 15,
                                              ((w >> 29) & 1) ? ",a" : "", static_cast<long long>(sext(w & 0x3FFFFF, 22) * 4));
            else if (op2 == 1) std::snprintf(buf, sizeof buf, "bp<cond=%d> %+lld", (w >> 25) & 15,
                                              static_cast<long long>(sext(w & 0x7FFFF, 19) * 4));
            else if (op2 == 3) std::snprintf(buf, sizeof buf, "br<rcond=%d> %s, %+lld", (w >> 25) & 7, rn((w >> 14) & 31),
                                              static_cast<long long>(sext(((w >> 20) & 3) << 14 | (w & 0x3FFF), 16) * 4));
            else if (op2 == 5 || op2 == 6) std::snprintf(buf, sizeof buf, "fb<cond=%d> %+lld", (w >> 25) & 15,
                                              static_cast<long long>(sext(w & ((op2 == 6) ? 0x3FFFFF : 0x7FFFF), (op2 == 6) ? 22 : 19) * 4));
            else std::snprintf(buf, sizeof buf, "fmt2 op2=%d 0x%08x", op2, w);
            return buf;
        }
        if (op == 2) {
            const bool i = (w >> 13) & 1;
            const char* opn = nullptr;
            switch (op3) {
                case 0x00: opn = "add"; break; case 0x10: opn = "addcc"; break;
                case 0x01: opn = "and"; break; case 0x11: opn = "andcc"; break;
                case 0x02: opn = "or"; break; case 0x12: opn = "orcc"; break;
                case 0x03: opn = "xor"; break; case 0x13: opn = "xorcc"; break;
                case 0x04: opn = "sub"; break; case 0x14: opn = "subcc"; break;
                case 0x05: opn = "andn"; break; case 0x06: opn = "orn"; break; case 0x07: opn = "xnor"; break;
                case 0x09: opn = "mulx"; break; case 0x0A: opn = "umul"; break; case 0x0B: opn = "smul"; break;
                case 0x0D: opn = "udivx"; break; case 0x2D: opn = "sdivx"; break;
                case 0x25: opn = ((w >> 12) & 1) ? "sllx" : "sll"; break;
                case 0x26: opn = ((w >> 12) & 1) ? "srlx" : "srl"; break;
                case 0x27: opn = ((w >> 12) & 1) ? "srax" : "sra"; break;
                case 0x2E: opn = "popc"; break;
                case 0x38: opn = "jmpl"; break;
                case 0x3C: opn = "save"; break; case 0x3D: opn = "restore"; break;
                case 0x3E: opn = rd ? "retry" : "done"; break;
                case 0x3A: opn = "tcc"; break;
                case 0x20: opn = "taddcc"; break; case 0x21: opn = "tsubcc"; break;
                case 0x22: opn = "taddcctv"; break; case 0x23: opn = "tsubcctv"; break;
                case 0x24: opn = "mulscc"; break; case 0x2F: opn = "movr"; break;
                case 0x34: opn = "fpop1"; break; case 0x35: opn = "fpop2"; break;
                default: break;
            }
            if (opn) {
                if (!strcmp(opn, "retry") || !strcmp(opn, "done"))
                    std::snprintf(buf, sizeof buf, "%s", opn);
                else if (i) {
                    if (!strcmp(opn, "popc")) std::snprintf(buf, sizeof buf, "popc %lld, %s", (long long)imm13, rn(rd));
                    else std::snprintf(buf, sizeof buf, "%s %s, %lld, %s", opn, rn(rs1), (long long)imm13, rn(rd));
                } else {
                    if (!strcmp(opn, "popc")) std::snprintf(buf, sizeof buf, "popc %s, %s", rn(rs2), rn(rd));
                    else std::snprintf(buf, sizeof buf, "%s %s, %s, %s", opn, rn(rs1), rn(rs2), rn(rd));
                }
                return buf;
            }
            if (op3 == 0x28) { std::snprintf(buf, sizeof buf, "rd/wr state sel=%d, %s", rs1, rn(rd)); return buf; }
            if (op3 == 0x2A) { std::snprintf(buf, sizeof buf, "rdpr %%preg%d, %s", rs1, rn(rd)); return buf; }
            if (op3 == 0x30) { std::snprintf(buf, sizeof buf, "wr state sel=%d, %s", rd, rn(rs1)); return buf; }
            if (op3 == 0x32) { std::snprintf(buf, sizeof buf, "wrpr %%preg%d", rd); return buf; }
            if (op3 == 0x36) { std::snprintf(buf, sizeof buf, "impdep1 0x%x", w & 0x1FFF); return buf; }
            std::snprintf(buf, sizeof buf, "op2 op3=0x%02x 0x%08x", op3, w);
            return buf;
        }
        // op == 3 loads/stores
        static const char* const lsn[] = {"lduw", "ldub", "lduh", "ldd", "stw", "stb", "sth", "std",
                                          "ldsw", "ldsb", "ldsh", "ldx", "?", "ldstub", "stx", "swap"};
        if (op3 >= 0x20) {
            std::snprintf(buf, sizeof buf, "op3=0x%02x f=%d, [%s + 0x%x]", op3, rd, rn(rs1), w & 0x1FFF);
            return buf;
        }
        const int low = op3 & 0x0F;
        std::snprintf(buf, sizeof buf, "%s%s %s, [%s + 0x%x]", lsn[low], (op3 & 0x10) ? "a" : "", rn(rd), rn(rs1),
                      w & 0x1FFF);
        return buf;
    }

    // ---------------- Execute one instruction on a strand ----------------
    void step_strand(int tid) {
        Strand& s = st[tid];

        // Wake from WFI when the strand's timer deadline is reached.
        if (s.waiting && mtime >= s.mtimecmp) s.waiting = false;

        // Interrupt level 10 is taken before fetch when IE=1 and 10 > PIL.
        if ((s.pstate & PSTATE_IE) && mtime >= s.mtimecmp && static_cast<int>(s.pil) < 10) {
            raise_trap(s, TT_TIMER);
            stats.timer_irqs++;
            mtime += 1;
            return;
        }

        const uint64_t cur_pc = s.pc, cur_npc = s.npc;
        uint32_t w = 0, ftt = 0;
        if (!fetch(s, cur_pc, w, ftt)) {
            if (trace) std::fprintf(stderr, "[trace] t%d pc=0x%016" PRIx64 " fetch-fault tt=0x%x\n", tid, cur_pc, ftt);
            trap_from_mmu(s, ftt, cur_pc, 2);
            mtime += 1;
            return;
        }
        if (trace) {
            std::fprintf(stderr, "[trace] t%d %c pc=0x%08" PRIx64 ": %08x  %s\n", tid,
                         (s.pstate & PSTATE_PRIV) ? 'k' : 'u', cur_pc, w, disasm(w, cur_pc).c_str());
        }

        double e = NJ_BASE_INSN;
        bool trapped = false;
        bool direct = false;
        uint64_t next_pc = cur_npc;
        uint64_t next_npc = cur_npc + 4;

        auto trap = [&](uint32_t tt, uint64_t fva, int acc = 0) {
            if (tt == TT_DATA_ACCESS || tt == TT_UNALIGNED || tt == TT_INSTR_ACCESS ||
                tt == TT_LDDF_UNALIGNED || tt == TT_STDF_UNALIGNED ||
                tt == TT_LDQF_UNALIGNED || tt == TT_STQF_UNALIGNED) {
                s.asr[ASR_FADDR - 16] = fva;
                s.asr[ASR_FSTAT - 16] = 1 | (acc == 1 ? 2 : 0) | (acc == 2 ? 4 : 0);
            }
            raise_trap(s, tt);
            trapped = true;
        };
        auto load = [&](uint64_t va, int width, bool le, uint64_t& out) -> bool {
            uint32_t tt = 0;
            if (!data_read(s, va, width, le, out, tt)) { trap(tt, va, 0); return false; }
            return true;
        };
        auto store = [&](uint64_t va, int width, uint64_t val, bool le) -> bool {
            uint32_t tt = 0;
            if (!data_write(s, va, width, val, le, tt)) { trap(tt, va, 1); return false; }
            return true;
        };
        const bool implicit_le = (s.pstate & PSTATE_CLE) != 0;
        const int rd = (w >> 25) & 31;
        const int op3 = (w >> 19) & 63;
        const int rs1 = (w >> 14) & 31;
        const bool i13 = ((w >> 13) & 1) != 0;
        const int rs2 = w & 31;
        const uint64_t imm13s = sext64(w & 0x1FFF, 13);
        auto rs1v = [&]() { return R(s, rs1); };
        auto op2v = [&]() { return i13 ? imm13s : R(s, rs2); };

        // ================= Format 1: CALL =================
        if (((w >> 30) & 3) == 1) {
            const uint64_t target = cur_pc + (sext64(w & 0x3FFFFFFF, 30) << 2);
            W(s, 15, cur_pc); // %o7 = address of the CALL instruction
            next_pc = cur_npc;
            next_npc = target;
            stats.cls_branch++;
        } else if (((w >> 30) & 3) == 0) {
            // ================= Format 2 =================
            const int op2 = (w >> 22) & 7;
            if (op2 == 0b100) { // SETHI
                W(s, rd, static_cast<uint64_t>((w & 0x3FFFFF) << 10)); // zero-extended 32-bit
                stats.cls_alu++; e += NJ_ALU;
            } else if (op2 == 0b001 || op2 == 0b010) { // BPcc / Bicc
                const bool annul = ((w >> 29) & 1) != 0;
                const int cond = (w >> 25) & 0xF;
                int cc = 0;
                uint64_t disp = 0;
                if (op2 == 0b010) {
                    disp = sext64(w & 0x3FFFFF, 22) << 2;
                } else {
                    const int cc1 = (w >> 21) & 1, cc0 = (w >> 20) & 1;
                    if (cc0 != 0) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                    cc = cc1 ? 1 : 0;
                    disp = sext64(w & 0x7FFFF, 19) << 2;
                }
                {
                    const uint64_t target = cur_pc + disp;
                    const bool taken = cond_true(cond, static_cast<uint32_t>(s.ccr), cc);
                    if (cond == 0x8) { // BA: always taken
                        if (annul) { next_pc = target; next_npc = target + 4; }
                        else { next_pc = cur_npc; next_npc = target; }
                    } else if (cond == 0x0) { // BN: never taken
                        if (annul) { next_pc = cur_pc + 8; next_npc = cur_pc + 12; }
                    } else if (taken) {
                        // Taken conditional branch executes the delay slot even with annul.
                        next_pc = cur_npc;
                        next_npc = target;
                    } else if (annul) {
                        next_pc = cur_pc + 8;
                        next_npc = cur_pc + 12;
                    }
                    stats.cls_branch++;
                }
            } else if (op2 == 0b101 || op2 == 0b110) { // FBPfcc / FBfcc
                if (!fp_enabled(s)) { trap(TT_FP_DISABLED, cur_pc); goto finish; }
                const bool annul = ((w >> 29) & 1) != 0;
                const int cond = (w >> 25) & 0xF;
                int fccn = 0;
                uint64_t disp = 0;
                if (op2 == 0b110) {
                    disp = sext64(w & 0x3FFFFF, 22) << 2;
                } else {
                    const int cc1 = (w >> 21) & 1, cc0 = (w >> 20) & 1;
                    fccn = (cc1 << 1) | cc0; // FBPfcc selects fcc0..fcc3
                    disp = sext64(w & 0x7FFFF, 19) << 2;
                }
                const uint64_t target = cur_pc + disp;
                const bool taken = fcc_cond_true(cond, fsr_fcc(s, fccn));
                if (cond == 0x8) { // FBA: always taken
                    if (annul) { next_pc = target; next_npc = target + 4; }
                    else { next_pc = cur_npc; next_npc = target; }
                } else if (cond == 0x0) { // FBN: never taken
                    if (annul) { next_pc = cur_pc + 8; next_npc = cur_pc + 12; }
                } else if (taken) {
                    next_pc = cur_npc;
                    next_npc = target;
                } else if (annul) {
                    next_pc = cur_pc + 8;
                    next_npc = cur_pc + 12;
                }
                stats.cls_branch++; e += NJ_ALU;
            } else if (op2 == 0b011) { // BPr: branch on integer register with prediction
                const bool annul = ((w >> 29) & 1) != 0;
                const int rcond = (w >> 25) & 7;
                if (((w >> 28) & 1) != 0 || rcond == 0 || rcond == 4) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                const uint64_t d16 = (static_cast<uint64_t>((w >> 20) & 3) << 14) | (w & 0x3FFF);
                const uint64_t target = cur_pc + (sext64(d16, 16) << 2);
                const int64_t v = static_cast<int64_t>(R(s, rs1));
                bool taken = false;
                switch (rcond) {
                    case 1: taken = v == 0; break;    // BRZ
                    case 2: taken = v <= 0; break;    // BRLEZ
                    case 3: taken = v < 0; break;     // BRLZ
                    case 5: taken = v != 0; break;    // BRNZ
                    case 6: taken = v > 0; break;     // BRGZ
                    case 7: taken = v >= 0; break;    // BRGEZ
                }
                if (taken) {
                    next_pc = cur_npc;
                    next_npc = target;
                } else if (annul) {
                    next_pc = cur_pc + 8;
                    next_npc = cur_pc + 12;
                }
                stats.cls_branch++; e += NJ_ALU;
            } else {
                trap(TT_ILLEGAL, cur_pc);
            }
        } else if (((w >> 30) & 3) == 2) {
            // ================= Format 3, op = 2 =================
            const uint64_t a = rs1v();
            const uint64_t b = op2v();
            if (op3 <= 0x0F || (op3 >= 0x10 && op3 <= 0x1F)) {
                const bool setcc = op3 >= 0x10;
                const int base = op3 & 0x0F;
                uint64_t res = 0;

                switch (base) {
                    case 0x00: res = a + b; break;                         // ADD
                    case 0x01: res = a & b; break;                         // AND
                    case 0x02: res = a | b; break;                         // OR
                    case 0x03: res = a ^ b; break;                         // XOR
                    case 0x04: res = a - b; break;                         // SUB
                    case 0x05: res = a & ~b; break;                        // ANDN
                    case 0x06: res = a | ~b; break;                        // ORN
                    case 0x07: res = ~(a ^ b); break;                      // XNOR
                    case 0x08: {                                           // ADDC
                        const int cin = static_cast<int>(s.ccr & 1);
                        res = a + b + static_cast<uint64_t>(cin);
                        W(s, rd, res);
                        if (setcc) set_cc_add(s, a, b, cin, res);
                        stats.cls_alu++; e += NJ_ALU;
                        goto finish;
                    }
                    case 0x09: {                                           // MULX
                        res = a * b;
                        W(s, rd, res);
                        stats.cls_mul++; e += NJ_MUL;
                        goto finish;
                    }
                    case 0x0A: {                                           // UMUL (deprecated)
                        const uint64_t prod = static_cast<uint64_t>(static_cast<uint32_t>(a)) *
                                              static_cast<uint64_t>(static_cast<uint32_t>(b));
                        s.y = (prod >> 32) & 0xFFFFFFFFULL;
                        W(s, rd, prod);
                        if (setcc) {
                            uint32_t ic = 0, xc = 0;
                            if (prod & 0x80000000ULL) ic |= 8;
                            if ((prod & 0xFFFFFFFFULL) == 0) ic |= 4;
                            if (prod >> 63) xc |= 8;
                            if (prod == 0) xc |= 4;
                            s.ccr = (s.ccr & ~0xFFULL) | (static_cast<uint64_t>(xc) << 4) | ic;
                        }
                        stats.cls_mul++; e += NJ_MUL;
                        goto finish;
                    }
                    case 0x0B: {                                           // SMUL (deprecated)
                        const int64_t sa = static_cast<int32_t>(static_cast<uint32_t>(a));
                        const int64_t sb = static_cast<int32_t>(static_cast<uint32_t>(b));
                        const uint64_t prod = static_cast<uint64_t>(sa * sb);
                        s.y = (prod >> 32) & 0xFFFFFFFFULL;
                        W(s, rd, prod);
                        if (setcc) {
                            uint32_t ic = 0, xc = 0;
                            if (prod & 0x80000000ULL) ic |= 8;
                            if ((prod & 0xFFFFFFFFULL) == 0) ic |= 4;
                            if (prod >> 63) xc |= 8;
                            if (prod == 0) xc |= 4;
                            s.ccr = (s.ccr & ~0xFFULL) | (static_cast<uint64_t>(xc) << 4) | ic;
                        }
                        stats.cls_mul++; e += NJ_MUL;
                        goto finish;
                    }
                    case 0x0C: {                                           // SUBC
                        const int cin = static_cast<int>(s.ccr & 1);
                        res = a - b - static_cast<uint64_t>(cin);
                        W(s, rd, res);
                        if (setcc) set_cc_sub(s, a, b, cin, res);
                        stats.cls_alu++; e += NJ_ALU;
                        goto finish;
                    }
                    case 0x0D: {                                           // UDIVX (64-bit / 64-bit)
                        if (b == 0) { trap(TT_DIV_ZERO, cur_pc); goto finish; }
                        W(s, rd, a / b);
                        stats.cls_mul++; e += NJ_MUL;
                        goto finish;
                    }
                    case 0x0E: {                                           // UDIV (deprecated 64/32)
                        const uint32_t divisor = static_cast<uint32_t>(b);
                        if (divisor == 0) { trap(TT_DIV_ZERO, cur_pc); goto finish; }
                        const uint64_t dividend = ((s.y & 0xFFFFFFFFULL) << 32) | (a & 0xFFFFFFFFULL);
                        const bool ovf = (dividend >> 32) >= divisor;
                        const uint32_t q = ovf ? 0xFFFFFFFFu : static_cast<uint32_t>(dividend / divisor);
                        const uint64_t res64 = static_cast<uint64_t>(q);
                        W(s, rd, res64);
                        s.y = 0;
                        if (setcc) {
                            uint32_t ic = 0, xc = 0;
                            if (q & 0x80000000u) ic |= 8;
                            if (q == 0) ic |= 4;
                            if (ovf) ic |= 2;
                            if (res64 >> 63) xc |= 8;
                            if (res64 == 0) xc |= 4;
                            s.ccr = (s.ccr & ~0xFFULL) | (static_cast<uint64_t>(xc) << 4) | ic;
                        }
                        stats.cls_mul++; e += NJ_MUL;
                        goto finish;
                    }
                    case 0x0F: {                                           // SDIV (deprecated 64/32)
                        const int32_t divisor = static_cast<int32_t>(static_cast<uint32_t>(b));
                        if (divisor == 0) { trap(TT_DIV_ZERO, cur_pc); goto finish; }
                        const int64_t dividend = static_cast<int64_t>(((s.y & 0xFFFFFFFFULL) << 32) | (a & 0xFFFFFFFFULL));
                        const int64_t q = dividend / static_cast<int64_t>(divisor);
                        bool ovf = false;
                        int32_t q32;
                        if (q > 0x7FFFFFFFLL) { q32 = 0x7FFFFFFF; ovf = true; }
                        else if (q < -0x80000000LL) { q32 = static_cast<int32_t>(0x80000000u); ovf = true; }
                        else q32 = static_cast<int32_t>(q);
                        const uint64_t res64 = static_cast<uint64_t>(static_cast<int64_t>(q32));
                        W(s, rd, res64);
                        s.y = 0;
                        if (setcc) {
                            uint32_t ic = 0, xc = 0;
                            if (q32 < 0) ic |= 8;
                            if (q32 == 0) ic |= 4;
                            if (ovf) ic |= 2;
                            if (static_cast<int64_t>(res64) < 0) xc |= 8;
                            if (res64 == 0) xc |= 4;
                            s.ccr = (s.ccr & ~0xFFULL) | (static_cast<uint64_t>(xc) << 4) | ic;
                        }
                        stats.cls_mul++; e += NJ_MUL;
                        goto finish;
                    }
                    default: trap(TT_ILLEGAL, cur_pc); goto finish;
                }

                W(s, rd, res);
                if (setcc) {
                    if (base <= 0x04) {
                        if (base == 0x00) set_cc_add(s, a, b, 0, res);
                        else if (base == 0x04) set_cc_sub(s, a, b, 0, res);
                        else set_cc_logic(s, res);
                    } else set_cc_logic(s, res);
                }
                stats.cls_alu++;
                e += NJ_ALU;
            } else if (op3 == 0x2D) { // SDIVX
                if (b == 0) { trap(TT_DIV_ZERO, cur_pc); goto finish; }
                if (static_cast<int64_t>(a) == std::numeric_limits<int64_t>::min() && static_cast<int64_t>(b) == -1) {
                    W(s, rd, a);
                } else {
                    W(s, rd, static_cast<uint64_t>(static_cast<int64_t>(a) / static_cast<int64_t>(b)));
                }
                stats.cls_mul++; e += NJ_MUL;
            } else if (op3 == 0x25 || op3 == 0x26 || op3 == 0x27) { // SLL/SRL/SRA (+X)
                const int x = (w >> 12) & 1;
                uint64_t cnt;
                if (i13) cnt = static_cast<uint64_t>(w & (x ? 0x3F : 0x1F));
                else cnt = (R(s, rs2)) & (x ? 0x3FULL : 0x1FULL);
                uint64_t res = 0;
                if (op3 == 0x25) {
                    res = a << cnt;
                    if (!x) res &= 0xFFFFFFFFULL;
                } else if (op3 == 0x26) {
                    if (x) res = a >> cnt;
                    else res = static_cast<uint64_t>(static_cast<uint32_t>(a) >> cnt);
                } else {
                    if (x) res = static_cast<uint64_t>(static_cast<int64_t>(a) >> cnt);
                    else res = static_cast<uint64_t>(static_cast<int64_t>(static_cast<int32_t>(static_cast<uint32_t>(a)) >> cnt));
                }
                W(s, rd, res);
                stats.cls_alu++; e += NJ_ALU;
            } else if (op3 == 0x2E) { // POPC
                if (rs1 != 0) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                W(s, rd, static_cast<uint64_t>(__builtin_popcountll(b)));
                stats.cls_alu++; e += NJ_ALU;
            } else if (op3 == 0x20 || op3 == 0x21 || op3 == 0x22 || op3 == 0x23 || op3 == 0x24) {
                // TADDcc, TSUBcc, TADDccTV, TSUBccTV (tagged add/sub) and MULScc.
                if (op3 == 0x24) { // MULScc (deprecated)
                    const uint32_t x = static_cast<uint32_t>(a);
                    const uint32_t nv = (((s.ccr >> 3) & 1) ^ ((s.ccr >> 1) & 1));
                    const uint32_t shifted = (x >> 1) | (nv << 31);
                    const uint32_t addend = (s.y & 1) ? static_cast<uint32_t>(b) : 0u;
                    const uint64_t sum = static_cast<uint64_t>(shifted) + addend;
                    W(s, rd, sum & 0xFFFFFFFFULL); // upper 32 bits of rd are undefined: zeroed here
                    const int32_t r32 = static_cast<int32_t>(static_cast<uint32_t>(sum));
                    const int64_t s32 = static_cast<int64_t>(static_cast<int32_t>(shifted)) +
                                        static_cast<int64_t>(static_cast<int32_t>(addend));
                    uint32_t ic = 0;
                    if (r32 < 0) ic |= 8;
                    if (r32 == 0) ic |= 4;
                    if (s32 != static_cast<int64_t>(r32)) ic |= 2;
                    if (static_cast<uint64_t>(shifted) + static_cast<uint64_t>(addend) > 0xFFFFFFFFULL) ic |= 1;
                    s.ccr = (s.ccr & ~0xFULL) | ic; // icc updated; xcc undefined (left unchanged)
                    s.y = ((s.y & 0xFFFFFFFFULL) >> 1) | ((static_cast<uint64_t>(x) & 1ULL) << 31);
                    stats.cls_mul++; e += NJ_MUL;
                } else {
                    const bool is_add = (op3 == 0x20 || op3 == 0x22);
                    const bool is_tv = (op3 == 0x22 || op3 == 0x23);
                    const uint64_t res = is_add ? (a + b) : (a - b);
                    const uint32_t a32 = static_cast<uint32_t>(a), b32 = static_cast<uint32_t>(b);
                    const bool arith_ovf = is_add
                        ? ((((a32 ^ b32) & 0x80000000u) == 0) && ((((a32 + b32) ^ a32) & 0x80000000u) != 0))
                        : ((((a32 ^ b32) & 0x80000000u) != 0) && ((((a32 - b32) ^ a32) & 0x80000000u) != 0));
                    const bool tag_ovf = ((a & 3) != 0) || ((b & 3) != 0) || arith_ovf;
                    if (is_tv && tag_ovf) { trap(TT_TAG_OVERFLOW, cur_pc); goto finish; }
                    W(s, rd, res);
                    if (is_add) set_cc_add(s, a, b, 0, res);
                    else set_cc_sub(s, a, b, 0, res);
                    // For TADDcc/TSUBcc (and TV when no trap) icc.V is the tag overflow flag.
                    s.ccr = (s.ccr & ~0x2ULL) | (tag_ovf ? 0x2ULL : 0ULL);
                    stats.cls_alu++; e += NJ_ALU;
                }
            } else if (op3 == 0x2C) { // MOVcc (integer or floating-point condition codes)
                const bool cc2 = ((w >> 18) & 1) != 0;
                const int cond = (w >> 14) & 0xF;
                uint64_t src;
                if (i13) src = sext64(w & 0x7FF, 11);
                else src = R(s, w & 0x1F);
                bool take = false;
                if (cc2) {
                    const int cc = (w >> 12) & 1;
                    const int cc0 = (w >> 11) & 1;
                    if (cc0 != 0) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                    take = cond_true(cond, static_cast<uint32_t>(s.ccr), cc);
                } else {
                    if (!fp_enabled(s)) { trap(TT_FP_DISABLED, cur_pc); goto finish; }
                    const int fccn = (w >> 11) & 3; // cc1 cc0 at bits 12:11
                    take = fcc_cond_true(cond, fsr_fcc(s, fccn));
                }
                if (take) W(s, rd, src);
                stats.cls_alu++; e += NJ_ALU;
            } else if (op3 == 0x2F) { // MOVr (deprecated)
                const int rcond = (w >> 10) & 7;
                if (rcond == 0 || rcond == 4) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                const int64_t v = static_cast<int64_t>(a);
                bool take = false;
                switch (rcond) {
                    case 1: take = v == 0; break;
                    case 2: take = v <= 0; break;
                    case 3: take = v < 0; break;
                    case 5: take = v != 0; break;
                    case 6: take = v > 0; break;
                    case 7: take = v >= 0; break;
                }
                if (take) {
                    const uint64_t src = i13 ? sext64(w & 0x3FF, 10) : R(s, rs2);
                    W(s, rd, src);
                }
                stats.cls_alu++; e += NJ_ALU;
            } else if (op3 == 0x28) { // RD state / STBAR / MEMBAR
                if (rs1 == 15) {
                    if (rd != 0) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                    // i=0: STBAR, i=1: MEMBAR (all memory models allowed; treated as ordering barrier)
                    stats.cls_system++; e += NJ_SYSTEM;
                } else {
                    uint64_t v = 0; uint32_t tt = 0;
                    if (!state_read(s, tid, rs1, cur_pc, v, tt)) { trap(tt, cur_pc); goto finish; }
                    W(s, rd, v);
                    stats.cls_system++; e += NJ_SYSTEM;
                }
            } else if (op3 == 0x30) { // WR state/ASR, SIR
                const int sel = rd;
                if (sel == 15) { // SIR: op=2, op3=0x30, rd=15, rs1=0, i=1 (V9 A.50)
                    if (rs1 != 0 || !i13) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                    if ((s.pstate & PSTATE_PRIV) != 0) {
                        if (s.tl >= MAXTL) {
                            // SIR with TL = MAXTL enters error_state: halt.
                            finished = true;
                            exit_code = 5;
                            stop_reason = "error_state: SIR with TL = MAXTL";
                            direct = true;
                            goto finish;
                        }
                        raise_sir(s);
                        stats.cls_system++; e += NJ_SYSTEM;
                        direct = true;
                    } else {
                        // User mode with SIR_enable = 0 (fixed implementation choice): NOP.
                        stats.cls_system++; e += NJ_SYSTEM;
                    }
                    goto finish;
                }
                if (sel >= 7 && sel <= 14) { trap(TT_ILLEGAL, cur_pc); goto finish; } // reserved selectors
                const uint64_t val = rs1v() ^ b;
                uint32_t tt = 0;
                if (!state_write(s, sel, val, tt)) { trap(tt, cur_pc); goto finish; }
                stats.cls_system++; e += NJ_SYSTEM;
            } else if (op3 == 0x2A) { // RDPR
                uint64_t v = 0; uint32_t tt = 0;
                if (!priv_read(s, rs1, v, tt)) { trap(tt, cur_pc); goto finish; }
                W(s, rd, v);
                stats.cls_system++; e += NJ_SYSTEM;
            } else if (op3 == 0x32) { // WRPR
                const int sel = rd;
                const uint64_t val = rs1v() ^ b;
                uint32_t tt = 0;
                if (!priv_write(s, sel, val, tt)) { trap(tt, cur_pc); goto finish; }
                stats.cls_system++; e += NJ_SYSTEM;
            } else if (op3 == 0x2B) { // FLUSHW (no windows to flush in this model)
                stats.cls_system++; e += NJ_SYSTEM;
            } else if (op3 == 0x31) { // SAVED / RESTORED
                if ((s.pstate & PSTATE_PRIV) == 0) { trap(TT_PRIV_OPCODE, cur_pc); goto finish; }
                const int fcn = rd;
                if (fcn == 0) { // SAVED
                    s.cansave++;
                    if (s.otherwin == 0) { if (s.canrestore > 0) s.canrestore--; }
                    else s.otherwin--;
                } else if (fcn == 1) { // RESTORED
                    s.canrestore++;
                    if (s.cleanwin < NWINDOWS - 1) s.cleanwin++;
                    if (s.otherwin == 0) { if (s.cansave > 0) s.cansave--; }
                    else s.otherwin--;
                } else { trap(TT_ILLEGAL, cur_pc); goto finish; }
                stats.cls_system++; e += NJ_SYSTEM;
            } else if (op3 == 0x38) { // JMPL
                const uint64_t target = a + b;
                if (target & 3ULL) { trap(TT_UNALIGNED, target); goto finish; }
                W(s, rd, cur_pc); // rd <- address of the JMPL
                next_pc = cur_npc;
                next_npc = target;
                stats.cls_branch++;
            } else if (op3 == 0x39) { // RETURN (JMPL + RESTORE window semantics)
                if (rd != 0) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                const uint64_t target = a + b;
                if (target & 3ULL) { trap(TT_UNALIGNED, target); goto finish; }
                if (s.canrestore == 0) {
                    const int wt = s.otherwin ? ((s.wstate >> 3) & 7) : (s.wstate & 7);
                    raise_trap(s, TT_FILL | (s.otherwin ? 0x20 : 0) | (wt << 2));
                    trapped = true;
                    goto finish;
                }
                s.cwp = norm_cwp(s.cwp - 1);
                if (s.canrestore > 0) s.canrestore--;
                s.cansave++;
                next_pc = cur_npc;
                next_npc = target;
                stats.cls_branch++;
            } else if (op3 == 0x3A) { // Tcc
                const int cond = (w >> 25) & 0xF;
                const int cc1 = (w >> 12) & 1;
                const int cc0 = (w >> 11) & 1;
                if (cc0 != 0) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                if (cond_true(cond, static_cast<uint32_t>(s.ccr), cc1)) {
                    const uint64_t src = R(s, rs1) + b;
                    const uint32_t sw = static_cast<uint32_t>(0x100 + (src & 0x7F));
                    if (sw == TT_SW_TRAP) stats.syscalls++;
                    trap(sw, cur_pc);
                } else {
                    stats.cls_branch++;
                }
            } else if (op3 == 0x3B) { // FLUSH (no caches modeled)
                stats.cls_system++; e += NJ_SYSTEM;
            } else if (op3 == 0x3C || op3 == 0x3D) { // SAVE / RESTORE
                const bool is_save = (op3 == 0x3C);
                const int wt = s.otherwin ? ((s.wstate >> 3) & 7) : (s.wstate & 7);
                if (is_save && s.cansave == 0) {
                    raise_trap(s, TT_SPILL | (s.otherwin ? 0x20 : 0) | (wt << 2));
                    trapped = true;
                    goto finish;
                }
                if (is_save && (s.cleanwin - s.canrestore) == 0) {
                    raise_trap(s, TT_CLEAN_WINDOW);
                    trapped = true;
                    goto finish;
                }
                if (!is_save && s.canrestore == 0) {
                    raise_trap(s, TT_FILL | (s.otherwin ? 0x20 : 0) | (wt << 2));
                    trapped = true;
                    goto finish;
                }
                const uint64_t val = a + b; // operands read from old window
                if (is_save) {
                    s.cwp = norm_cwp(s.cwp + 1);
                    s.cansave--;
                    if (s.otherwin == 0) s.canrestore++;
                    else s.otherwin--;
                } else {
                    s.cwp = norm_cwp(s.cwp - 1);
                    s.canrestore--;
                    s.cansave++;
                    if (s.cleanwin < NWINDOWS - 1) s.cleanwin++;
                }
                W(s, rd, val); // result written to new window
                stats.cls_system++; e += NJ_SYSTEM;
            } else if (op3 == 0x3E) { // DONE / RETRY
                if ((s.pstate & PSTATE_PRIV) == 0) { trap(TT_PRIV_OPCODE, cur_pc); goto finish; }
                const int fcn = rd;
                if (s.tl == 0 || fcn > 1) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                restore_tstate(s);
                if (fcn == 1) { s.pc = s.tpc; s.npc = s.tnpc; }
                else { s.pc = s.tnpc; s.npc = s.tnpc + 4; }
                direct = true;
                stats.cls_system++; e += NJ_SYSTEM;
            } else if (op3 == 0x36) { // IMPDEP1: T2M mobile extensions
                if (!i13) {
                    const int funct8 = (w >> 5) & 0xFF;
                    const uint64_t av = R(s, rs1), bv = R(s, w & 0x1F);
                    uint64_t res = 0;
                    bool handled = true;
                    switch (funct8) {
                        case 0x00: res = vadd_b8(av, bv); stats.cls_simd++; e += NJ_SIMD; break;
                        case 0x01: res = vsub_b8(av, bv); stats.cls_simd++; e += NJ_SIMD; break;
                        case 0x02: res = vmul_b8(av, bv); stats.cls_simd++; e += NJ_SIMD; break;
                        case 0x03: res = vmax_u8(av, bv); stats.cls_simd++; e += NJ_SIMD; break;
                        case 0x04: res = vmin_u8(av, bv); stats.cls_simd++; e += NJ_SIMD; break;
                        case 0x05: res = vadd_h4(av, bv); stats.cls_simd++; e += NJ_SIMD; break;
                        case 0x06: res = vsub_h4(av, bv); stats.cls_simd++; e += NJ_SIMD; break;
                        case 0x07: res = vadd_w2(av, bv); stats.cls_simd++; e += NJ_SIMD; break;
                        case 0x08: res = vsub_w2(av, bv); stats.cls_simd++; e += NJ_SIMD; break;
                        case 0x09: res = crc32c_byte(static_cast<uint32_t>(av), static_cast<uint8_t>(bv & 0xFF));
                                   stats.cls_crc++; e += NJ_CRC; break;
                        case 0x0A: {
                            uint32_t c = static_cast<uint32_t>(av);
                            for (int k = 0; k < 4; ++k) c = crc32c_byte(c, static_cast<uint8_t>((bv >> (8 * k)) & 0xFF));
                            res = c;
                            stats.cls_crc++; e += NJ_CRC; break;
                        }
                        default: handled = false; break;
                    }
                    if (!handled) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                    W(s, rd, res);
                } else {
                    const uint32_t imm = w & 0x1FFF;
                    if (imm == 0x100) { // WFI (nonprivileged T2M extension)
                        s.waiting = true;
                        stats.wfi_count++;
                        stats.cls_system++; e += NJ_SYSTEM;
                    } else if (imm >= 0x110 && imm <= 0x112) { // HINT 0..2
                        const uint64_t hn = imm - 0x110;
                        s.asr[ASR_HINT - 16] = hn;
                        stats.last_hint = hn;
                        stats.hints[hn <= 2 ? hn : 3]++;
                        stats.cls_system++; e += NJ_SYSTEM;
                    } else {
                        trap(TT_ILLEGAL, cur_pc); goto finish;
                    }
                }
            } else if (op3 == 0x34 || op3 == 0x35) { // FPop1 / FPop2
                uint32_t fp_tt = 0;
                if (!exec_fpop(s, w, op3, fp_tt)) { trap(fp_tt, cur_pc); goto finish; }
                stats.cls_fp++; e += NJ_FP;
            } else {
                trap(TT_ILLEGAL, cur_pc);
            }
        } else {
            // ================= Format 3, op = 3: loads, stores, atomics =================
            const int rd_f = rd;
            const bool alt = (op3 & 0x10) != 0;
            auto make_ea = [&](uint64_t& ea, bool& le, int& asi_out) -> bool {
                if (!alt) {
                    ea = R(s, rs1) + (i13 ? imm13s : R(s, rs2));
                    le = implicit_le;
                    return true;
                }
                int asi;
                if (i13) {
                    asi = static_cast<int>(s.asi & 0xFF);
                    ea = R(s, rs1) + imm13s;
                } else {
                    asi = (w >> 5) & 0xFF;
                    ea = R(s, rs1) + R(s, rs2);
                }
                if ((s.pstate & PSTATE_PRIV) == 0 && (asi & 0x80) == 0) {
                    trap(TT_PRIV_ACTION, cur_pc);
                    return false;
                }
                le = (asi & 0x08) != 0;
                asi_out = asi;
                return true;
            };
            const int low = op3 & 0x0F;
            // Floating-point loads and stores: op3 0x20..0x27 and alternate-space
            // forms 0x30..0x37 (V9 Table 33; 0x31 and 0x35 are reserved in V9).
            if ((op3 >= 0x20 && op3 <= 0x27) || (op3 >= 0x30 && op3 <= 0x37)) {
                const bool falt = (op3 & 0x10) != 0;
                const int fop = op3 & 0x0F;
                if (falt && (fop == 1 || fop == 5)) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                if ((fop == 1 || fop == 5) && rd > 1) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                if (!fp_enabled(s)) { trap(TT_FP_DISABLED, cur_pc); goto finish; }
                if ((fop == 2 || fop == 6) && (rd & 2) != 0) {
                    // LDQF/STQF: quad register field bit 1 set -> invalid_fp_register.
                    s.fsr = (s.fsr & ~(7ULL << 14)) | (6ULL << 14);
                    trap(TT_FP_OTHER, cur_pc);
                    goto finish;
                }
                uint64_t ea = 0;
                bool le = true;
                int asi = 0;
                if (!make_ea(ea, le, asi)) goto finish;
                const bool is_store = fop >= 4;
                const int req_align = ((fop == 1 || fop == 5) && rd == 1) ? 8 : 4;
                if ((ea & static_cast<uint64_t>(req_align - 1)) != 0) {
                    trap(TT_UNALIGNED, ea, is_store ? 1 : 0);
                    goto finish;
                }
                if ((fop == 3 || fop == 7) && (ea & 4ULL) != 0) { // LDDF / STDF
                    trap(is_store ? TT_STDF_UNALIGNED : TT_LDDF_UNALIGNED, ea, is_store ? 1 : 0);
                    goto finish;
                }
                if ((fop == 2 || fop == 6) && (ea & 0xCULL) != 0) { // LDQF / STQF
                    trap(is_store ? TT_STQF_UNALIGNED : TT_LDQF_UNALIGNED, ea, is_store ? 1 : 0);
                    goto finish;
                }
                if (!is_store) {
                    if (fop == 0) { // LDF / LDFA
                        uint64_t v = 0;
                        if (!load(ea, 4, le, v)) goto finish;
                        const int d = fdec(rd, 1);
                        s.fpr[d] = static_cast<uint32_t>(v);
                        fp_dirty(s, d, 1);
                    } else if (fop == 3) { // LDDF / LDDFA: V9 6.3.1.2 (LE reverses word order)
                        uint64_t w0 = 0, w1 = 0;
                        if (!load(ea, 4, le, w0)) goto finish;
                        if (!load(ea + 4, 4, le, w1)) goto finish;
                        const int d = fdec(rd, 2);
                        s.fpr[d] = static_cast<uint32_t>(le ? w1 : w0);
                        s.fpr[(d + 1) & 63] = static_cast<uint32_t>(le ? w0 : w1);
                        fp_dirty(s, d, 2);
                    } else if (fop == 2) { // LDQF / LDQFA: four words -> quad register
                        uint64_t wv[4] = {0, 0, 0, 0};
                        for (int k = 0; k < 4; ++k) {
                            if (!load(ea + 4ULL * static_cast<uint64_t>(k), 4, le, wv[k])) goto finish;
                        }
                        const int d = fdec(rd, 3);
                        for (int k = 0; k < 4; ++k) {
                            s.fpr[(d + k) & 63] = static_cast<uint32_t>(wv[le ? (3 - k) : k]);
                        }
                        fp_dirty(s, d, 4);
                    } else { // fop == 1: LDFSR (rd=0) / LDXFSR (rd=1)
                        const int width = (rd == 1) ? 8 : 4;
                        uint64_t v = 0;
                        if (!load(ea, width, le, v)) goto finish;
                        // Writable FSR fields: cexc, aexc, fcc0, TEM, RD, fcc1..3.
                        const uint64_t mask = 0x0000003FCF800FFFULL;
                        if (rd == 1) s.fsr = (s.fsr & ~mask) | (v & mask);
                        else s.fsr = (s.fsr & ~0xCF800FFFULL) | (v & 0xCF800FFFULL);
                    }
                } else {
                    if (fop == 4) { // STF / STFA
                        if (!store(ea, 4, s.fpr[fdec(rd, 1)], le)) goto finish;
                    } else if (fop == 7) { // STDF / STDFA (LE: low word first in memory)
                        const int d = fdec(rd, 2);
                        if (!store(ea, 4, s.fpr[(d + (le ? 1 : 0)) & 63], le)) goto finish;
                        if (!store(ea + 4, 4, s.fpr[(d + (le ? 0 : 1)) & 63], le)) goto finish;
                    } else if (fop == 6) { // STQF / STQFA
                        const int d = fdec(rd, 3);
                        for (int k = 0; k < 4; ++k) {
                            const int r = d + (le ? (3 - k) : k);
                            if (!store(ea + 4ULL * static_cast<uint64_t>(k), 4, s.fpr[r & 63], le)) goto finish;
                        }
                    } else { // fop == 5: STFSR (rd=0) / STXFSR (rd=1); then ftt <- 0
                        const int width = (rd == 1) ? 8 : 4;
                        if (!store(ea, width, s.fsr, le)) goto finish;
                        s.fsr &= ~(7ULL << 14);
                    }
                }
                stats.cls_fp++; e += NJ_FP;
                goto finish;
            }
            if (op3 == 0x2D || op3 == 0x3D) { // PREFETCH / PREFETCHA (no caches; no fault)
                uint64_t ea = 0; bool le = true; int asi = 0;
                if (!make_ea(ea, le, asi)) goto finish;
                stats.cls_mem++; e += NJ_MEM;
                goto finish;
            }
            if (op3 == 0x03 || op3 == 0x13 || op3 == 0x07 || op3 == 0x17) {
                // Deprecated LDD / LDDA (0x03/0x13) and STD / STDA (0x07/0x17).
                if ((rd_f & 1) != 0) { trap(TT_ILLEGAL, cur_pc); goto finish; }
                uint64_t ea = 0; bool le = true; int asi = 0;
                if (!make_ea(ea, le, asi)) goto finish;
                if ((ea & 7ULL) != 0) { trap(TT_UNALIGNED, ea, (op3 == 0x07 || op3 == 0x17) ? 1 : 0); goto finish; }
                if (op3 == 0x03 || op3 == 0x13) { // LDD / LDDA (LE: even reg = word at ea+4, V9 6.3.1.2)
                    uint64_t w0 = 0, w1 = 0;
                    if (!load(ea, 4, le, w0)) goto finish;
                    if (!load(ea + 4, 4, le, w1)) goto finish;
                    W(s, rd_f, (le ? w1 : w0) & 0xFFFFFFFFULL);
                    W(s, (rd_f + 1) & 31, (le ? w0 : w1) & 0xFFFFFFFFULL);
                } else { // STD / STDA
                    if (!store(ea, 4, R(s, (rd_f + (le ? 1 : 0)) & 31), le)) goto finish;
                    if (!store(ea + 4, 4, R(s, (rd_f + (le ? 0 : 1)) & 31), le)) goto finish;
                }
                stats.cls_mem++; e += NJ_MEM;
                goto finish;
            }
            // Determine operation
            enum Op { OP_LD, OP_ST, OP_SWAP, OP_LDSTUB, OP_CAS } kind;
            int width = 0;
            bool sign_ext = false;
            int cas_op3 = 0;
            if (op3 == 0x3C || op3 == 0x3E) { kind = OP_CAS; cas_op3 = op3; }
            else if (low == 0x0F && (op3 == 0x0F || op3 == 0x1F)) { kind = OP_SWAP; width = 4; }
            else if (low == 0x0D && (op3 == 0x0D || op3 == 0x1D)) { kind = OP_LDSTUB; width = 1; }
            else if (low == 0x00 && (op3 == 0x00 || op3 == 0x10)) { kind = OP_LD; width = 4; }
            else if (low == 0x01 && (op3 == 0x01 || op3 == 0x11)) { kind = OP_LD; width = 1; }
            else if (low == 0x02 && (op3 == 0x02 || op3 == 0x12)) { kind = OP_LD; width = 2; }
            else if (low == 0x08 && (op3 == 0x08 || op3 == 0x18)) { kind = OP_LD; width = 4; sign_ext = true; }
            else if (low == 0x09 && (op3 == 0x09 || op3 == 0x19)) { kind = OP_LD; width = 1; sign_ext = true; }
            else if (low == 0x0A && (op3 == 0x0A || op3 == 0x1A)) { kind = OP_LD; width = 2; sign_ext = true; }
            else if (low == 0x0B && (op3 == 0x0B || op3 == 0x1B)) { kind = OP_LD; width = 8; }
            else if (low == 0x04 && (op3 == 0x04 || op3 == 0x14)) { kind = OP_ST; width = 4; }
            else if (low == 0x05 && (op3 == 0x05 || op3 == 0x15)) { kind = OP_ST; width = 1; }
            else if (low == 0x06 && (op3 == 0x06 || op3 == 0x16)) { kind = OP_ST; width = 2; }
            else if (low == 0x0E && (op3 == 0x0E || op3 == 0x1E)) { kind = OP_ST; width = 8; }
            else { trap(TT_ILLEGAL, cur_pc); goto finish; }

            if (kind == OP_CAS) {
                // CAS address is [rs1] only; ASI from imm_asi (i=0) or %asi (i=1).
                const uint64_t ea = R(s, rs1);
                int asi;
                if (i13) asi = static_cast<int>(s.asi & 0xFF);
                else asi = (w >> 5) & 0xFF;
                if ((s.pstate & PSTATE_PRIV) == 0 && (asi & 0x80) == 0) { trap(TT_PRIV_ACTION, cur_pc); goto finish; }
                const bool le = (asi & 0x08) != 0;
                const int cw = (cas_op3 == 0x3E) ? 8 : 4;
                if ((ea & static_cast<uint64_t>(cw - 1)) != 0) { trap(TT_UNALIGNED, ea, 1); goto finish; }
                // A CAS behaves as a store, so the location must be writable even
                // when the compare fails (SPARC V9 A.9).
                { uint64_t pa = 0; uint32_t wtt = 0;
                  if (!translate(s, ea, 1, pa, wtt)) { trap(wtt, ea, 1); goto finish; } }
                uint64_t old = 0;
                if (!load(ea, cw, le, old)) goto finish;
                // V9 CASA/CASXA: compare uses r[rs2]; if equal, swap r[rd] with memory.
                // In both cases r[rd] receives the (zero-extended) old memory value.
                const uint64_t compare = R(s, rs2);
                const uint64_t newval = R(s, rd_f);
                const uint64_t cmpv = (cw == 4) ? (compare & 0xFFFFFFFFULL) : compare;
                if (old == cmpv) {
                    if (!store(ea, cw, newval, le)) goto finish;
                }
                W(s, rd_f, old);
                stats.cls_atomic++; e += NJ_ATOMIC;
                goto finish;
            }
            uint64_t ea = 0; bool le = true; int asi = 0;
            if (!make_ea(ea, le, asi)) goto finish;
            if (kind == OP_LD) {
                uint64_t v = 0;
                if (!load(ea, width, le, v)) goto finish;
                if (sign_ext) {
                    if (width == 1) v = sext64(v, 8);
                    else if (width == 2) v = sext64(v, 16);
                    else if (width == 4) v = sext64(v, 32);
                }
                W(s, rd_f, v);
                stats.cls_mem++; e += NJ_MEM;
            } else if (kind == OP_ST) {
                if (!store(ea, width, R(s, rd_f), le)) goto finish;
                stats.cls_mem++; e += NJ_MEM;
            } else if (kind == OP_SWAP) {
                uint64_t old = 0;
                if (!load(ea, 4, le, old)) goto finish;
                if (!store(ea, 4, R(s, rd_f) & 0xFFFFFFFFULL, le)) goto finish;
                W(s, rd_f, old & 0xFFFFFFFFULL); // upper 32 bits of rd are set to zero
                stats.cls_atomic++; e += NJ_ATOMIC;
            } else if (kind == OP_LDSTUB) {
                uint64_t old = 0;
                if (!load(ea, 1, le, old)) goto finish;
                if (!store(ea, 1, 0xFFULL, le)) goto finish;
                W(s, rd_f, old & 0xFFULL);
                stats.cls_atomic++; e += NJ_ATOMIC;
            }
        }

    finish:
        if (trapped) { mtime += 1; return; }
        if (!direct) {
            s.pc = next_pc;
            s.npc = next_npc;
        }
        s.insns++;
        stats.retired++;
        stats.dyn_energy_nj += e;
        mtime += 1;
    }

    // ---------------- Main run loop ----------------
    void run() {
        while (!finished && mtime < max_cycles) {
            bool ran = false;
            for (int attempt = 0; attempt < num_strands && !finished; ++attempt) {
                const int idx = static_cast<int>(next_strand);
                next_strand = static_cast<uint64_t>((next_strand + 1) % static_cast<uint64_t>(num_strands));
                Strand& s = st[idx];
                const bool wakeable = !s.waiting || (mtime >= s.mtimecmp);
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
        o << "  \"isa\": \"T2M ISA v2.0 (full SPARC V9 ISA + T2M mobile extensions)\",\n";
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
          << ", \"atomic\": " << stats.cls_atomic << ", \"system\": " << stats.cls_system
          << ", \"fp\": " << stats.cls_fp << "},\n";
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
        std::fprintf(stderr, "[t2emu] classes: alu=%" PRIu64 " mul=%" PRIu64 " mem=%" PRIu64 " simd=%" PRIu64 " crc=%" PRIu64 " branch=%" PRIu64 " atomic=%" PRIu64 " system=%" PRIu64 " fp=%" PRIu64 "\n",
                     stats.cls_alu, stats.cls_mul, stats.cls_mem, stats.cls_simd, stats.cls_crc, stats.cls_branch, stats.cls_atomic, stats.cls_system, stats.cls_fp);
        std::fprintf(stderr, "[t2emu] energy (analytical model, not measured): dynamic=%.2f uJ total=%.2f uJ avg_power=%.1f mW sim_time=%.4f ms at 1.4 GHz, static=%.0f mW\n",
                     dyn_uj, total_uj, avg_mw, seconds * 1000.0, STATIC_POWER_MW);
        std::fprintf(stderr, "[t2emu] strand_insns=[%" PRIu64 ", %" PRIu64 ", %" PRIu64 ", %" PRIu64 "] leds=0x%02x dvfs_req=%u\n",
                     st[0].insns, st[1].insns, st[2].insns, st[3].insns,
                     static_cast<unsigned>(mmio[DEV_GPIO]), static_cast<unsigned>(mmio[DEV_PMU]));
    }
};

void usage(FILE* f) {
    std::fprintf(f,
        "t2emu - Kestrel T2M / Thingmabob full-system emulator (T2M ISA v2.0, full SPARC V9 ISA)\n"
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

void set_entry(Machine& m, uint64_t entry) {
    for (int i = 0; i < MAX_STRANDS; ++i) {
        m.st[i].pc = entry;
        m.st[i].npc = entry + 4;
    }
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

    {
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
            set_entry(m, entry);
        } else {
            size_t n = 0;
            if (!m.load_file(kernel_path, 0, RAM_SIZE, &n)) {
                std::fprintf(stderr, "t2emu: cannot read kernel '%s'\n", kernel_path.c_str());
                return 2;
            }
            set_entry(m, 0);
        }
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
