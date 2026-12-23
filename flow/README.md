# Kestrel T2M core: LibreLane / OpenROAD ASIC flow

This folder contains the real RTL-to-GDS flow used to produce
`die/thingmabob.gds`. It uses **LibreLane 3.1.0rc1** (Classic flow, OpenROAD
26.4.post5 backend) with the **SkyWater SKY130A open PDK** and the
`sky130_fd_sc_hd` high-density standard-cell library. It is an ASIC
standard-cell layout, not an FPGA design. It contains **no SRAM macros** and no
memory compiler blocks: the RTL register files synthesize into standard-cell
flip-flops.

These files are not a foundry-qualified tapeout package. Read the limits in
[`die/README.md`](../die/README.md) before using the layout.

## Files

| File | Purpose |
| --- | --- |
| `config.json` | LibreLane Classic configuration: `NUM_STRANDS=4` (4-strand P-core), 80 ns (12.5 MHz) signoff clock, 16 ns IO delays, `FP_CORE_UTIL=12`, `PL_TARGET_DENSITY_PCT=13`, 3-corner MCSTA, GRT/DRT diode-only antenna repair, `RUN_MAGIC_WRITE_LEF=false` |
| `constraints.sdc` | Pin delays, clock uncertainty/transition, derate, max fanout/transition/capacitance, reset false path; reads `CLOCK_PERIOD` and `IO_DELAY_CONSTRAINT` from the flow config |
| `checkpoint/` | Clean routed ODB (`routed.odb`, Git LFS), 80 ns signoff SDC, netlist header/Verilog header and baseline metrics used to run the deterministic signoff tail locally and in GitHub Actions |
| `reports/` | Small archived signoff reports and metrics copied from the completed runs (`final_metrics.json`, 3-corner pre-PnR and post-route timing metrics, the failed 50 ns target timing metrics, Magic/KLayout DRC, XOR, Netgen LVS, antenna summary, disconnected pins, wirelength, synthesis metrics, manufacturability report) |
| `build_final.py` | Regenerates `die/thingmabob.die.json` and the archived `flow/reports/` files from the local `flow/runs/` directories (copies the final GDS; renders the PNG only if missing or with `--render`) |
| `runs/` | Full run directories (git-ignored; large) |

## Configuration choices and provenance

- **RTL:** `rtl/kestrel_t2m_core.v`, synthesized with `NUM_STRANDS=4` (the
  full 4-strand P-core configuration of the parameterized core).
- **Clock:** physical implementation started at a **50 ns (20 MHz) target**.
  Post-route SS STA on the routed design showed a **-21.36 ns setup
  violation** at 50 ns (8,082 violating endpoints), driven by a ~124-cell
  combinational path with slow input slews under the SS corner. The
  **signed-off clock is 80 ns (12.5 MHz)** with 16 ns input/output delays
  (20% of period): post-route setup worst slack is SS +2.814 ns, TT +33.900 ns,
  FF +45.603 ns, and hold worst slack is SS +0.898 ns, TT +0.329 ns,
  FF +0.114 ns, with 0 setup/hold violations in all three corners.
- **Synthesis:** `AREA 3` strategy, `MAX_FANOUT_CONSTRAINT=64`,
  `MAX_TRANSITION_CONSTRAINT=2.0`, `MAX_CAPACITANCE_CONSTRAINT=0.5`.
- **Floorplan:** `FP_CORE_UTIL=12`, `PL_TARGET_DENSITY_PCT=13`; the 169,929
  standard-cell/tap/buffer/antenna-diode instances (including 7,689
  `sky130_fd_sc_hd__diode_2` antenna cells) plus 392,960 fill/decap cells route
  cleanly on the five routing layers.
- **Antenna repair:** GRT pre-DRT diode repair used
  `GRT_ANTENNA_REPAIR_ITERS=10`, `GRT_ANTENNA_REPAIR_MARGIN=10` and reached
  0/0 violations before DRT. Post-DRT, five OpenROAD
  `repair_antennas sky130_fd_sc_hd__diode_2 -ratio_margin 10 -diode_only`
  rounds with `detailed_route` reruns (seed 42, 64 iterations) reduced the
  residual from 820 nets / 1,155 pins to 0 / 0. The committed config sets
  `DRT_ANTENNA_REPAIR_DIODE_ONLY=true` and `DRT_ANTENNA_REPAIR_ITERS=10` for
  in-flow repair.
- **Timing/STA:** `RUN_POST_CTS_RESIZER_TIMING=true`, `RUN_MCSTA=true`,
  `STA_THREADS=4`, corners `nom_tt_025C_1v80`, `max_ss_100C_1v60`,
  `min_ff_n40C_1v95`. OpenROAD clock-skew reporting and 3-corner post-route STA
  completed (6.7 minutes for post-route STA). Post-route max slew/cap DRVs
  remain: SS 31,272 slew / 4,652 cap, TT 2,231 / 1,072, FF 1 / 499; these are
  reported, not fixed.
- **Magic.WriteLEF / antenna properties:** `RUN_MAGIC_WRITE_LEF=false` because
  Magic.WriteLEF wrote a 0-byte LEF in an earlier resumed run.
  `Odb.CheckDesignAntennaProperties` requires that LEF view, so signoff runs
  pass `-S Odb.CheckDesignAntennaProperties`.
- **LVS:** Magic SPICE extraction from routed DEF/LEF
  (`MAGIC_EXT_USE_GDS=false`) compared by Netgen against the synthesized
  netlist including all 7,689 antenna diode cells; circuits match uniquely
  with 0 unmatched devices/nets/pins. GDS integrity is checked separately by
  Magic DRC, KLayout DRC and KLayout-vs-Magic XOR (0 differences).
- **Disabled reports/gates:** `RUN_IRDROP_REPORT=false` (no IR-drop/EM claim).
  `ERROR_ON_TR_DRC`, `ERROR_ON_MAGIC_DRC`, `ERROR_ON_KLAYOUT_DRC`,
  `ERROR_ON_XOR_ERROR`, `ERROR_ON_LVS_ERROR`, `ERROR_ON_ILLEGAL_OVERLAPS`,
  `ERROR_ON_DISCONNECTED_PINS` and `ERROR_ON_PDN_VIOLATIONS` are `true`; the
  clean signoff tail passes all of them.

## Provenance of the committed layout

The committed GDS was produced in resumed local stages with LibreLane
3.1.0rc1: synthesis and pre-PnR STA (`final6`/`prepnr80`), floorplan through
global routing with GRT antenna repair (`final11`), detailed routing plus the
five external diode-only antenna repair/DRT rounds (`final13`, clean routed
ODB), and the clean signoff tail (`final17`/`final18`) from that routed ODB.
The clean routed ODB, with antenna diode signal and power connections complete,
is archived as `flow/checkpoint/routed.odb` (Git LFS). The archived
`timing_prepnr_metrics.json` was re-run at the 80 ns signoff clock on the same
synthesized netlist; `timing_postroute_metrics.json` is the 3-corner
post-route STA of the clean routed layout at 80 ns.
`timing_50ns_failed_metrics.json` archives the failed 50 ns post-route STA
(-21.363 ns SS setup slack, 8,082 violations) measured on the intermediate
routed design with 494 antenna-violating nets before the final diode repair
rounds. `flow/build_final.py` regenerates `die/thingmabob.die.json` and
`flow/reports/` from the local `flow/runs/` directories; the run directories
themselves are git-ignored. The resumed signoff tail ran with
`DRT_ANTENNA_REPAIR_ITERS=1` and `DRT_ANTENNA_REPAIR_DIODE_ONLY=false`; the
committed `flow/config.json` enables diode-only DRT repair (`10` iterations)
for full RTL-to-GDS runs. DetailedRouting is skipped in the resumed tail and
in CI, so these two DRT values do not change the committed GDS or reports.

Because a full RTL-to-GDS run takes several hours, the signoff tail can be
re-run deterministically from the routed checkpoint:

```bash
python3 - <<'PY'
import json
root = "/path/to/repo"
metrics = json.load(open(f"{root}/flow/checkpoint/baseline_metrics.json"))
state = {
    "json_h": f"{root}/flow/checkpoint/kestrel_t2m_core.h.json",
    "odb": f"{root}/flow/checkpoint/routed.odb",
    "sdc": f"{root}/flow/checkpoint/signoff80.sdc",
    "vh": f"{root}/flow/checkpoint/kestrel_t2m_core.vh",
    "metrics": metrics,
}
json.dump(state, open("/tmp/state_in.json", "w"))
PY
librelane --pdk-root "$PDK_ROOT" --run-tag ci \
  -F Odb.RemoveRoutingObstructions \
  -S Odb.CheckDesignAntennaProperties \
  -i /tmp/state_in.json flow/config.json
python3 tests/asic_check.py flowrun flow/runs/ci die/thingmabob.die.json
```

This checkpoint -> full signoff tail is exactly what `.github/workflows/asic.yml`
runs in Docker with `ghcr.io/librelane/librelane:3.1.0rc1`, followed by the
independent GDS/manifest/report checker. The same workflow's `test` job runs
`make test` and `python3 tests/asic_check.py die` on the committed artifacts.

A full RTL-to-GDS run (not run in CI) uses the same command without `-F`, `-S`
and `-i`; it is long (hours) and may need additional DRT antenna repair rounds
or skipping `Odb.CheckDesignAntennaProperties` when Magic.WriteLEF is disabled.

## Tool versions used

- LibreLane 3.1.0rc1 (Classic flow)
- Yosys 0.71 with plugins
- OpenROAD 26.4.post5
- OpenSTA 2026-09-26
- Magic 8.3.706
- Netgen 1.5.333
- KLayout 0.30.14
- Sky130A PDK from the open_pdks / Ciel distribution, version
  `2fdf40d5736413bb321c31418462aefc17b919b8`

## Checking

```bash
python3 tests/asic_check.py die
make die-check
make dieshot
```

`tests/asic_check.py` parses the GDSII independently, verifies the manifest
hashes and geometry, decodes the annotated dieshot PNG and checks its
metadata/pixel hash, and verifies the archived report hashes and contents
(DRC 0, XOR 0, LVS unique match, antenna 0/0, clean 3-corner post-route timing
at 80 ns). `make dieshot` re-renders `die/thingmabob_dieshot.png` from the
committed GDS with the same stdlib-only renderer that CI runs on the fresh GDS;
the overlay measurements (class and zone counts, pin ticks, strap pairs) are
derived from that GDS at render time, while the zone rectangles are fixed
bay-index ranges on the computed 15 x 15 power-bay grid.
