# Thingmabob Kestrel T2M core: real Sky130A ASIC die

This folder holds a real, placed-and-routed SkyWater SKY130A standard-cell
layout (`sky130_fd_sc_hd`) synthesized from `rtl/kestrel_t2m_core.v` with
**LibreLane 3.1.0rc1** (Classic flow, OpenROAD 26.4.post5). It uses the
**full 4-strand P-core** RTL configuration (`NUM_STRANDS=4`), contains **no
SRAM macros** and no FPGA fabric. It is a core-only, pre-tapeout open-source
flow result, not foundry-qualified signoff, not taped out and not fabricated
silicon.

## Files

| File | Description |
| --- | --- |
| `thingmabob.gds` | Real GDSII v3 stream-out, library/top cell `kestrel_t2m_core`, **223,367,576 bytes**, SHA-256 `0ef68abe87325af49e3ff810e7c4f0a0006a57c8985fc6311588cf83f0ffc803`; stored in Git LFS |
| `thingmabob.die.json` | Machine-readable manifest (schema `thingmabob-asic-die-1`): input/GDS/PNG hashes, parsed geometry, hierarchy, layer counts, metrics, hashed report list and signoff summary |
| `thingmabob_dieshot.png` | 1600 × 1806 RGB annotated die diagram rasterized directly from the flattened GDSII geometry (renderer `thmb-asic-dieshot-5`), 5,146,712 bytes, SHA-256 `c6da3f38185d8dc9b45c09ca19657e192f04b8494127661b4039e7abdff8dc96`; dark optical-style base with translucent green/blue measured placement-density zones (each green box prints its std-cell and fill+tap counts), bold labels, edge-pin ticks and captions, a power-grid callout and a title/legend band; overlay counts, pin ticks and strap data are derived from the same GDS stream, while the zone rectangles are fixed bay-index ranges on the computed 15 x 15 power-bay grid; stylized palette/lighting, **not a micrograph** |

## Geometry and composition

- **Bounds:** 2205.335 × 2216.055 µm (die area 4,887,140 µm² = 4.887 mm²;
  core area 4,810,390 µm² = 4.810 mm², 806 rows, 3,844,620 sites).
- **Placed instances:** 562,889 total = 169,929 standard-cell / tap / buffer /
  logic / antenna-diode cells (including **7,689 `sky130_fd_sc_hd__diode_2`
  antenna diodes**) plus 392,960 fill/decap cells. No macros, no SRAM
  (`design__instance__count__macros = 0`).
- **Standard-cell utilization:** 18.62% (standard-cell area 895,623 µm²; fill
  area 3,914,770 µm²). Low utilization is intentional to close routing and
  antenna repair at this cell count; it is not an area-optimized floorplan.
- **GDSII:** version 3, **148 structures** (top cell + 147 leaf structures, all
  `sky130_fd_sc_hd__*` standard cells), **34 layer/datatype pairs**, top cell
  `562,889` SREFs, `2,016,040` boundaries and `396` texts; flattened hierarchy
  has `26,716,052` boundary instances and `27,880,221` boundary+path elements.
- **Routing:** 5-layer Sky130 metal stack routed by OpenROAD detailed route
  (seed 42, 64 iterations) with **12,520,358 µm** total wire length and
  **865,111 vias** (all single-cut), `route__drc_errors = 0`, and `0 / 0`
  remaining antenna net/pin violations after five diode-only repair rounds.
- **RTL register files** synthesize into standard-cell flip-flops; there are no
  SRAM macros, padframe, IO ring, analog blocks, MMU, 64 MiB RAM or SoC
  peripherals in this core-only layout.

## Timing (3-corner OpenSTA)

Physical implementation started at a **50 ns (20 MHz)** target. Post-route SS
setup at 50 ns failed by **-21.36 ns** (8,082 violating endpoints) because of a
long combinational path with slow input slews at the SS corner. The **signed-off
clock is 80 ns (12.5 MHz)** with 16 ns input/output delays (20% of period).
Setup/hold pass with zero violations at all three corners at 80 ns:

| Corner | Pre-PnR setup WS (ns) | Pre-PnR hold WS (ns) | Post-route setup WS (ns) | Post-route hold WS (ns) |
| --- | ---: | ---: | ---: | ---: |
| `nom_tt_025C_1v80` (TT 25 °C, 1.80 V) | +52.029 | +0.196 | +33.900 | +0.329 |
| `max_ss_100C_1v60` (SS 100 °C, 1.60 V) | +40.919 | +0.624 | +2.814 | +0.898 |
| `min_ff_n40C_1v95` (FF -40 °C, 1.95 V) | +56.213 | +0.042 | +45.603 | +0.114 |

The failed 50 ns measurement is archived in
`flow/reports/timing_50ns_failed_metrics.json` (50 ns clock, 10 ns IO delays,
measured on the intermediate routed design with 494 antenna-violating nets
before the final diode repair rounds): SS setup slack -21.363 ns with 8,082
violations, TT +9.807 ns, FF +21.599 ns, hold 0 violations.

Timing setup: `RUN_MCSTA=true`, `STA_THREADS=4`, 5% derate, 0.25 ns clock
uncertainty, ideal reset network with false path, `RUN_POST_CTS_RESIZER_TIMING=true`.
**DRV limit:** post-route max slew/cap violations remain: SS 31,272 slew /
4,652 cap, TT 2,231 / 1,072, FF 1 / 499. Setup/hold closure does not imply DRV
closure.

## Signoff results (open-source tools)

| Check | Result | Details |
| --- | --- | --- |
| Magic DRC | **0 errors** | `reports/drc.magic.lyrdb` has no items; 22-minute Magic run on the final GDS |
| KLayout DRC | **0 errors** across 257 rule entries (256 rule categories + totals key) | `flow/reports/klayout_drc.json` (Sky130 KLayout DRC deck) |
| KLayout vs. Magic XOR | **0 differences** | `flow/reports/klayout_xor.log`: `Total XOR differences: 0` |
| Detailed-route DRC | **0 errors** | `route__drc_errors = 0`; antenna 0 net / 0 pin violations |
| Netgen LVS | **PASS: unique match** | 95,683 devices and 93,665 nets on both sides; 0 device/net/property/unmatched errors |
| Antenna | **PASS: 0 nets / 0 pins** | GRT pre-DRT diode repair plus five post-DRT OpenROAD `repair_antennas ... -diode_only` rounds with DRT reruns (residual 820 → 494 → 113 → 30 → 3 → 1 → 0) |
| Illegal overlap | **0** | `magic__illegal_overlap__count = 0` |
| Disconnected pins | **0 / 0 critical** | `design__disconnected_pin__count = 0` checked on the clean routed ODB |
| Synthesis | clean | 0 unmapped cells, 0 check errors, 0 lint errors, 0 inferred latches |
| Manufacturability report | DRC/LVS/Antenna Passed | `flow/reports/manufacturability.rpt` |

**LVS extraction note:** Magic SPICE extraction reads the routed DEF/LEF
(`MAGIC_EXT_USE_GDS=false`), not the GDS directly; Netgen compares it with the
synthesized netlist including all 7,689 antenna diodes. GDS integrity is checked
separately by Magic DRC, KLayout DRC and KLayout-vs-Magic XOR (0 differences).

**LVS gate/connection fix:** external OpenROAD diode-repair scripts originally
wrote ODB files without global PG connections, leaving 4,554 late antenna diodes
with dangling power pins. LibreLane FillInsertion's `write_views` wrote the
final DEF/ODB with logical connections restored; the fixed ODB has 7,689
connected diodes, 0 dangling PG pins and needs no reroute.

## Provenance and CI

- **Flow:** `flow/config.json` (LibreLane 3.1.0rc1). Synthesis, floorplan,
  placement, CTS, global routing and the first DRT run used the full Classic
  flow. Post-DRT antenna repair used five external OpenROAD diode-only
  repair rounds with DRT reruns; the resulting clean routed ODB (antenna 0/0,
  DRC 0, PG connected) is archived at `flow/checkpoint/routed.odb` (Git LFS).
- **Signoff tail:** the final GDS and all signoff checks come from resumed
  LibreLane stages (`final17`/`final18`) run from that clean routed checkpoint
  with 80 ns signoff constraints, `RUN_MAGIC_WRITE_LEF=false`,
  `-F Odb.RemoveRoutingObstructions -S Odb.CheckDesignAntennaProperties`.
  `flow/runs/final18/flow.log` shows the signoff tail completing through stage
  80/80 and writing `flow/runs/final18/final/`.
- **Report owner:** `flow/build_final.py` regenerates `die/thingmabob.die.json`
  and `flow/reports/` from the local git-ignored `flow/runs/` directories. The
  resumed tail ran with `DRT_ANTENNA_REPAIR_ITERS=1` and
  `DRT_ANTENNA_REPAIR_DIODE_ONLY=false`; DetailedRouting is skipped in the
  resumed tail and in CI, so those two DRT values do not change the committed
  GDS or reports.
- **CI:** `.github/workflows/asic.yml` has a `test` job that runs `make test`
  and `python3 tests/asic_check.py die`, and a `gds` job that pulls LibreLane
  3.1.0rc1, restores the routed checkpoint from Git LFS and re-runs this exact
  signoff tail in Docker, then verifies the fresh GDS, 3-corner STA, DRC, XOR,
  LVS and manufacturability reports with `tests/asic_check.py flowrun` and
  uploads the fresh GDS, dieshot and reports. CI runs the signoff tail from the
  checkpoint (about an hour), not the several-hour full RTL-to-GDS flow.

## Skipped, disabled or limited items

- **50 ns target missed:** physical implementation was routed at 50 ns (20 MHz);
  post-route SS setup at 50 ns failed by 21.36 ns (8,082 violations). Signoff
  reports and the committed config use 80 ns (12.5 MHz) with 16 ns IO delays.
  A fresh run from `flow/config.json` starts at 80 ns and may produce a slightly
  different layout.
- **Magic.WriteLEF disabled:** `RUN_MAGIC_WRITE_LEF=false` (earlier resumed
  run produced an empty LEF); `Odb.CheckDesignAntennaProperties` was skipped
  because it requires that LEF view.
- **IR-drop/EM/thermal/DFM not run:** `RUN_IRDROP_REPORT=false`; no IR-drop,
  electromigration, thermal, density, DFM, package, ESD or reliability signoff.
- **DRVs remain:** post-route max slew/cap violations listed above are reported,
  not fixed.
- **Power-grid violation checker:** the gate is enabled
  (`ERROR_ON_PDN_VIOLATIONS=true`); it ran in the full-flow stage (`final6`,
  metric 0) but was not re-run in the resumed tail (the PDN was not regenerated).
  The CI baseline metric carries `design__power_grid_violation__count = 0`.
- **Resumed-flow provenance:** the committed GDS comes from resumed local
  stages with an archived routed checkpoint, not from a single uninterrupted
  RTL-to-GDS invocation; the antenna repair loop required manual rounds.

## Limits

- Open-source pre-tapeout result, **not foundry-qualified signoff**, not taped
  out and not measured silicon.
- Core-only: no padframe, IO cells, analog, MMU, caches, 64 MiB RAM or SoC
  peripherals; no SRAM macros and no FPGA fabric.
- Full 4-strand P-core configuration only; the 2P + 2E SoC cluster is not
  implemented in this die.
- Timing uses three open PDK STA corners with ideal clocks/reset and no
  extracted-package or IR-drop effects; setup/hold closure at 80 ns does not
  imply max-transition/capacitance or signoff-quality closure.
- LVS uses DEF/LEF SPICE extraction, not direct GDS extraction; GDS is checked
  by DRC and XOR instead.
- The annotated dieshot PNG is a stylized deterministic optical-style
  rasterization of the real GDSII geometry with overlays derived from the same
  GDS: green/blue rectangles are fixed bay-index ranges on the computed 15 x 15
  power-bay grid showing measured placement density from top-cell SREF counts
  (the green zones are ~80% fill/tap cells and only ~13% to ~29% denser in
  standard cells than the die-wide bay mean, and every box prints both counts);
  they are not hard macros or functional blocks. Pin ticks, layer tags and group
  captions come from top-cell TEXT records; the power-grid callout comes from the
  30 met4 + 30 met5 long top-level strap rectangles, anchored to the computed
  zone edges. It is not a micrograph or fabricated-silicon measurement.

## Checking

```bash
python3 tests/asic_check.py die
make die-check
make dieshot
```

`tests/asic_check.py` independently parses `thingmabob.gds` and
`thingmabob_dieshot.png`, checks every hash, geometry, hierarchy and layer
count, validates the manifest and archived reports, and confirms DRC 0, XOR 0,
LVS unique match, antenna 0/0 and clean 3-corner post-route timing at 80 ns.
