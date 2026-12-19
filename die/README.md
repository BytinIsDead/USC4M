# Thingmabob Kestrel T2M core ASIC die

This folder contains the real GDSII layout of the **2-strand E-core
`kestrel_t2m_core`** RTL, built with **LibreLane 3.0.19** (Classic flow,
OpenROAD place-and-route) on **Sky130A** with the `sky130_fd_sc_hd`
high-density standard-cell library. It is a **standard-cell ASIC core**, not an
FPGA design, and it contains **no SRAM macros** or memory-compiler blocks: the
RTL register files synthesized into standard-cell flip-flops.

It is a **pre-tapeout open-source flow result**, not foundry-qualified signoff,
not taped out and not fabricated silicon.

## Files

| File | Description |
| --- | --- |
| `thingmabob.gds` | Primary GDSII layout: Magic streamout of the routed core, 165,529,336 bytes, 113 structures, top cell `kestrel_t2m_core`, 577,051 SREFs, 1,366,425 top-level boundaries, 376 top-level texts. |
| `thingmabob_dieshot.png` | 1600 × 1600 RGB die-shot-style PNG rasterized directly from the GDSII hierarchy by `tools/render_asic_dieshot.py` (16 rendered Sky130 layer/datatype pairs). Colours and optics are stylized, not a micrograph. |
| `thingmabob.die.json` | Manifest with SHA-256 hashes, geometry counts, die metrics, signoff summary and limits. |

`thingmabob.gds` is stored with Git LFS because it is 165,529,336 bytes. After
cloning, run `git lfs install` and `git lfs pull` to fetch the real GDS file;
without Git LFS, the working tree contains only a 134-byte pointer file and
`make die-check` or `make dieshot` cannot read the layout.

Primary GDS SHA-256:
`20a02dc10b980518bab0a1ea343d5f0651dd03efbe74f98cbe6bf05d9657c9ce`.
The same GDS is in the flow output
`flow/runs/pnr2l/final/gds/kestrel_t2m_core.gds` (byte-identical).

The flow configuration and notes are in [`flow/`](../flow/README.md); small
archived reports and metrics are in [`flow/reports/`](../flow/reports/).

## Layout summary

| Metric | Value |
| --- | --- |
| Top cell | `kestrel_t2m_core` (library `kestrel_t2m_core`, GDSII v3) |
| Die size | 1543.61 × 1554.33 µm = 2.39928 mm² |
| Core area | 2.34644 mm² |
| PDK / standard cells | Sky130A / `sky130_fd_sc_hd` |
| RTL configuration | `NUM_STRANDS=2` (2-strand E-core), 100 ns (10 MHz) clock |
| Placed instances | 577,051 total: 105,716 standard-cell/tap/buffer/logic instances plus 471,335 fill/decap cells |
| Standard-cell utilization | 29.25% of core (stdcells 686,366 µm²; fill 1,660,080 µm²) |
| Macros / SRAM macros / padcells | 0 / 0 / 0 |
| Routed wirelength / vias | 7,569,162 µm / 601,903 vias (single-cut) |
| Flattened geometry | 21,094,694 boundary instances, 33 layer/datatype pairs; 22,312,687 flattened boundary/path elements across all pairs; 16,185,726 elements on the 16 rendered layer/datatype pairs |
| GDS structures / top SREFs | 113 / 577,051 |

The core is filled with `sky130_fd_sc_hd` standard cells and fill/decap cells
only. There are no SRAM banks, macro blocks, analog blocks, padframe, IO ring,
MMU, caches, 64 MiB RAM or SoC peripherals in this layout. No FPGA fabric or
bitstream is involved.

## Flow provenance

The design was run with the committed `flow/config.json` and
`flow/constraints.sdc`, split across resumed runs because of VM time and memory
limits:

1. `flow/runs/synth2` — Yosys synthesis and lint checks.
2. `flow/runs/timing2` — pre-PnR STA (`OpenROAD.STAPrePNR`) after synthesis.
3. `flow/runs/pnr2e` — floorplan through global routing.
4. `flow/runs/pnr2i` — detailed routing through RCX, antenna checks, fill
   insertion and disconnected-pin/wirelength reports.
5. `flow/runs/pnr2j` — Magic/KLayout streamout, Magic LEF, antenna properties,
   KLayout XOR vs Magic, and Magic DRC.
6. `flow/runs/pnr2k` — KLayout DRC and DRC checkers.
7. `flow/runs/pnr2l` — Magic SPICE extraction, illegal-overlap check, Netgen
   LVS, LVS/timing checker steps and manufacturability report; the flow
   reached stage 80/80 with the listed steps skipped or disabled.

## Results

| Check | Result | Source |
| --- | --- | --- |
| Detailed routing DRC | **0** route DRC errors (`route__drc_errors=0`; DRT converged 39,768 → 0 over 8 iterations) | `flow/reports/detailed_routing_metrics.json` |
| Magic DRC | **0** violations (empty lyrdb) | `flow/reports/magic_drc.lyrdb`, `magic_drc.log` |
| KLayout DRC | **0** violations across 257 rules | `flow/reports/klayout_drc.json`, `klayout_drc.lyrdb` |
| KLayout vs Magic XOR | **0** differences | `flow/reports/klayout_xor.log` |
| Magic illegal overlap | **0** (empty feedback) | `flow/reports/final_metrics.json` |
| Disconnected pins | **0** disconnected, **0** critical | `flow/reports/disconnected_pins_metrics.json` |
| Netgen LVS | **PASS** — circuits match uniquely; 72,385 devices and 72,486 nets on both sides; 0 unmatched devices/nets/pins. Extraction used Magic SPICE from the routed DEF/LEF (`MAGIC_EXT_USE_GDS=false`), not direct GDS extraction | `flow/reports/lvs.netgen.rpt`, `lvs.netgen.json` |
| Antenna | **FAILED** — 1,158 violating nets, 2,844 violating pins, 0 antenna diodes | `flow/reports/antenna_summary.rpt`, `final_metrics.json` |
| Pre-PnR setup timing | Positive worst slack in all three corners: SS 65.40 ns, TT 72.24 ns, FF 74.96 ns; 0 setup violations | `flow/reports/timing_prepnr_metrics.json` |
| Pre-PnR hold timing | Positive worst slack: FF 0.053 ns, TT 0.217 ns, SS 0.682 ns; 0 hold violations | `flow/reports/timing_prepnr_metrics.json` |
| Pre-PnR max slew / max cap | Violations reported: max slew 11,771 (SS) / 4,497 (TT, FF); max cap 323 (SS) / 1 (TT, FF) | `flow/reports/timing_prepnr_metrics.json` |
| Post-route timing | **Not run** — see limits | — |
| Independent artifact check | **PASS** (`python3 tests/asic_check.py die`): GDSII, manifest, PNG source/pixel hashes and 15 report hashes verified | `tests/asic_check.py` |

`flow/reports/manufacturability.rpt` is the LibreLane summary: DRC Passed, LVS
Passed, Antenna Failed (2,844 pin violations, 1,158 net violations).

LVS provenance: the Magic SPICE netlist was extracted from the routed DEF/LEF
(`MAGIC_EXT_USE_GDS=false`, the LibreLane default), and Netgen compared that
netlist with the synthesized netlist. It was not a direct GDS extraction. GDS
integrity is checked separately by Magic DRC, KLayout DRC and KLayout-vs-Magic
XOR (0 differences).

## Limits and skipped steps

- **Post-route timing is not available.** `OpenROAD.STAPostPNR` hung in
  OpenROAD clock-skew reporting on this machine, so finishing runs skipped it
  and set `RUN_MCSTA=false`. The timing values in `final_metrics.json` are
  carried from the pre-PnR STA (`timing2`), not post-route STA. The
  Setup/Hold violation checkers in the final flow therefore do not constitute
  post-route timing closure. Pre-PnR max-slew and max-cap violations remain as
  listed above.
- **LVS extraction basis.** Netgen LVS passed on Magic SPICE extracted from the
  routed DEF/LEF, not directly from the GDS. Direct GDS checks are Magic DRC,
  KLayout DRC and KLayout-vs-Magic XOR (all clean).
- **Antenna check failed.** 1,158 nets / 2,844 pins violate antenna rules.
  `RUN_ANTENNA_REPAIR=false` because OpenROAD `repair_antennas` hit a maze
  router heap-underflow error during diode insertion. DRT jumper-only antenna
  repair ran, but antenna violations remain and 0 diodes were inserted.
- **Skipped/disabled flow options.**
  - `RUN_POST_CTS_RESIZER_TIMING=false` (OpenROAD crashed inside
    `repair_timing`; setup slack was already large).
  - `RUN_IRDROP_REPORT=false`; no IR-drop, EM, thermal, density, DFM, package,
    ESD or reliability signoff was performed.
  - `ERROR_ON_*` gates were set false so the flow writes reports and the final
    GDS even when checks flag problems.
- **Core-only scope.** The layout has no padframe, IO ring, analog blocks,
  MMU, caches, 64 MiB RAM or SoC peripherals. It is the 2-strand E-core RTL
  configuration (`NUM_STRANDS=2`) at a 100 ns clock, not the full 4-strand P-core
  or the 2P + 2E SoC cluster.
- **Not silicon, not tapeout.** This is an open-source tool result and is not
  foundry-qualified signoff. No tapeout or fabrication occurred.
- **Dieshot rendering.** `thingmabob_dieshot.png` is a deterministic
  rasterization of the real GDSII hierarchy using an illustrative Sky130
  optical palette. It is not an image-generation model output, not a
  micrograph and not a measurement of fabricated silicon.

## Checking and re-rendering

```bash
git lfs install && git lfs pull   # after a fresh clone, fetch the real GDS
python3 tests/asic_check.py die   # or: make die-check
make dieshot                      # re-render PNG from die/thingmabob.gds
```

`tests/asic_check.py` parses the GDSII stream independently of LibreLane/Magic,
checks library/version/units, top-cell counts, flattened layer/datatype counts,
hierarchy bounds, manifest/input/report hashes, and decodes the PNG to verify its
source hash, pixel hash and basic die/package contrast. The flow outputs under
`flow/runs/` are large intermediates and are git-ignored; the archived reports
in `flow/reports/` are included.
