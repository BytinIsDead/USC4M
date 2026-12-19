# Kestrel T2M core: LibreLane / OpenROAD ASIC flow

This folder contains the real RTL-to-GDS flow used to produce
`die/thingmabob.gds`. It uses **LibreLane 3.0.19** (Classic flow, OpenROAD
backend) with the **SkyWater SKY130 open PDK** and the
`sky130_fd_sc_hd` high-density standard-cell library. It is an ASIC
standard-cell layout, not an FPGA design. It contains **no SRAM macros** and no
memory compiler blocks: the RTL register files synthesize into standard-cell
flip-flops.

These files are not a foundry-qualified tapeout package. Read the limits in
[`die/README.md`](../die/README.md) before using the layout.

## Files

| File | Purpose |
| --- | --- |
| `config.json` | LibreLane Classic configuration (`kestrel_t2m_core`, `NUM_STRANDS=2`, 100 ns clock, 25% core utilization) |
| `constraints.sdc` | Pin delays, clock uncertainty/transition, derate, max fanout/transition/capacitance, and reset false path |
| `reports/` | Small archived reports and metrics copied from the completed runs (`final_metrics.json`, `timing_prepnr_metrics.json`, `lvs.netgen.rpt`, `klayout_drc.json`, DRC/XOR/antenna/disconnected-pin/wirelength reports) |
| `runs/` | Full run directories (git-ignored; large) |

## Configuration choices

- **RTL:** `rtl/kestrel_t2m_core.v`, synthesized with `NUM_STRANDS=2` (the
  2-strand E-core configuration of the parameterized core). The 4-strand P-core
  configuration exceeded the available workspace memory during Yosys ABC
  mapping; see the root README for that limit.
- **Clock:** 100 ns period (10 MHz), SDC-setup from the LibreLane base SDC with
  reset treated as a false path / ideal network to avoid a massive reset buffer
  tree.
- **Synthesis:** `AREA 3` strategy, `MAX_FANOUT_CONSTRAINT=64`,
  `MAX_TRANSITION_CONSTRAINT=2.0`, `MAX_CAPACITANCE_CONSTRAINT=0.5`.
- **Floorplan:** `FP_CORE_UTIL=25`, `PL_TARGET_DENSITY_PCT=30` so the 105,716
  standard-cell/tap/buffer/logic instances (plus 471,335 fill/decap cells) route
  cleanly on the five routing layers.
- **Skipped steps / options:**
  - Pre-PnR STA ran after synthesis (`timing2`, `OpenROAD.STAPrePNR`). The
    post-route `OpenROAD.STAPostPNR` step hung in OpenROAD clock-skew reporting
    on this machine while checking multiple corners, so it was excluded from
    the finishing runs and `RUN_MCSTA=false` is set. No post-route timing
    signoff is claimed.
  - `RUN_POST_CTS_RESIZER_TIMING=false` because OpenROAD crashed inside
    `repair_timing` in this design; setup slack was already large.
  - `RUN_ANTENNA_REPAIR=false` because OpenROAD `repair_antennas` hit a maze
    router heap-underflow error during diode insertion. DRT jumper-only
    antenna repair ran, but antenna violations remain (see reports).
  - `RUN_IRDROP_REPORT=false`; no IR-drop analysis is claimed.
  - LVS uses Magic SPICE extracted from the routed DEF/LEF
    (`MAGIC_EXT_USE_GDS=false`), not direct GDS extraction; GDS integrity is
    checked separately by Magic/KLayout DRC and KLayout-vs-Magic XOR.
  - `ERROR_ON_*` checker flags are false so the flow writes all reports and the
    final GDS even when DRC/LVS/antenna/timing checks report problems. The
    reports are archived unmodified in `reports/`.

## Tool versions used

- LibreLane 3.0.19
- Yosys 0.62
- OpenROAD `dcf36133a369abc8f3c5e5738cd4d82e4903c0e0` (2026-02-17 build)
- Magic 8.3.623
- Netgen 1.5.316
- KLayout 0.30.7
- Sky130A PDK from the open_pdks / Ciel distribution (SkyWater SKY130)

## Running

A full run needs the LibreLane environment with `PDK_ROOT` set to a Ciel-managed
Sky130A PDK root, plus enough RAM and time:

```bash
librelane --pdk-root "$PDK_ROOT" --run-tag kestrel_final flow/config.json
```

The die in `die/` came from the same configuration split into resumed runs
because of VM time and memory limits: synthesis and pre-PnR timing (`synth2`,
`timing2`), floorplan through global route (`pnr2e`), detailed route through
RCX (`pnr2i`), streamout, Magic DRC and XOR (`pnr2j`), KLayout DRC (`pnr2k`),
and SPICE extraction, Netgen LVS and final checks (`pnr2l`). The primary GDS is
`flow/runs/pnr2j/01-magic-streamout/kestrel_t2m_core.gds`, copied to
`die/thingmabob.gds` (also byte-identical to
`flow/runs/pnr2l/final/gds/kestrel_t2m_core.gds`); small reports and metrics
are copied to `flow/reports/`. Resume tails of the flow were run with `-S` for failed or
hung steps (`-S OpenROAD.STAPostPNR` from post-RCX state) and with KLayout DRC
resumed from the saved post-Magic-DRC state.

## Checking

```bash
python3 tests/asic_check.py die
make die-check
make dieshot
```

`tests/asic_check.py` parses the GDSII independently, verifies the manifest
hashes and geometry, decodes the dieshot PNG and checks its metadata/pixel hash,
and verifies the archived report hashes.
