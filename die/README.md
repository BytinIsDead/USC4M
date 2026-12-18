# Thingmabob THMB-1000 Die File

`die/thingmabob.gds` is a valid GDSII stream (version 600) containing an
architectural floorplan for the **Thingmabob THMB-1000** SoC and the
**Kestrel T2M** CPU cluster. `die/thingmabob.svg` is a vector preview of the
same floorplan, and `die/thingmabob.die.json` is a machine-readable manifest.

> **Illustrative only — not a fabricated chip or tapeout data.**
> This die file is generated from the THMB-1000 specification by a Python
> script. It is **not** synthesized from the RTL, **not** placed and routed,
> **not** checked with DRC/LVS/ERC/antenna rules, and **not** tied to a foundry
> PDK or process node. Cell geometry, macro sizes, pad ring and layer numbers
> are illustrative. Do not send this file to a foundry.

The floorplan shows the **target specification** (2 P-cores + 2 E-cores,
64 MiB RAM). The working RTL prototype is one 4-strand P-core with a bare-metal
V9 subset and no MMU, devices or caches.

## Files

| File | Description |
| --- | --- |
| [`thingmabob.gds`](thingmabob.gds) | GDSII stream v600, library `THINGMABOB_THMB1000`, top cell `THINGMABOB_DIE`; 690,226 bytes, 71,827 records, 9 structures, 16,804 SREFs |
| [`thingmabob.svg`](thingmabob.svg) | Visual preview (1800 × 1450 px); open in any browser |
| [`thingmabob.die.json`](thingmabob.die.json) | Manifest: die geometry, 14 blocks, 81 subblocks, 72-pad map, layer map, area summary, SREF counts |
| [`../tools/gen_die.py`](../tools/gen_die.py) | Deterministic generator (Python 3 standard library only) |
| [`../tests/die_check.py`](../tests/die_check.py) | Independent GDSII / SVG / manifest checker |

GDSII conventions: user unit = 1 µm, database unit = 1 nm (`UNITS` =
0.001 user units and 1e-9 m), origin at the lower-left corner of the die,
+x right, +y up. Die size is 12,000 µm × 12,000 µm = 12,000,000 × 12,000,000
database units (12.0 mm × 12.0 mm, 144.0 mm²).

## Die summary

| Metric | Value |
| --- | --- |
| Die | 12.0 × 12.0 mm = 144.00 mm² |
| Core boundary | 10.72 × 10.72 mm (640–11,360 µm) = 114.9184 mm² |
| Block field | 10.6 × 10.6 mm (700–11,300 µm) = 112.36 mm² |
| Placed blocks | 14 blocks, 81 subblocks, 97.16 mm² |
| Channels / halo | 15.20 mm² (13.5% of the block field) |
| CPU cluster | 2 × P-core (4 strands) + 2 × E-core (2 strands) = 12 threads in the target spec |
| Shared RAM | 4 × 16 MiB slices = 8 banks per slice × 2 MiB = 32 banks = 64 MiB |
| Pad ring | 72 pads, 18 per side, 600 µm pitch, 160 × 160 µm cells at 300 µm from each edge |
| Pad split | 21 VDD, 21 VSS (42 power/ground), 30 signal/test |
| Fabric | Spine 10,600 × 600 µm, 4 lanes + central spine, 8 crossbar nodes |
| GDS leaves | 8 leaf cells + 1 top cell = 9 structures |
| GDS references | 16,676 standard-cell tiles, 8 P-core RF macros, 4 E-core RF macros, 32 SRAM banks, 8 fabric nodes, 72 pads, 4 align marks (16,804 SREFs) |

Area allocation of the 112.36 mm² block field:

| Category | Area | Share |
| --- | --- | --- |
| Shared RAM (4 × 16 MiB) | 39.52 mm² | 35.2% |
| CPU cores (2 P + 2 E) | 29.52 mm² | 26.3% |
| Other logic (fabric, MMU, system, peripherals, memory controller, I/O & test) | 28.12 mm² | 25.0% |
| Channels / halo | 15.20 mm² | 13.5% |

## Floorplan

Coordinates are in micrometres, origin lower-left, matching GDSII (+y up).
The SVG preview flips y for screen coordinates.

```text
 y=12000 +--------------------------------------------------------------+
         |  seal ring + 72-pad ring (18 pads per side, 600 um pitch)    |
 y=11300 |  +--------------------------------------------------------+  |
         |  | P-CORE 0  P-CORE 1  | E-CORE 0 | E-CORE 1 |CLK/RST/PMU|  |
         |  | 2700x3600 2700x3600 |1400x3600 |1400x3600 | 1600x3600  |  |
         |  +----------+----------+----------+----------+------------+  |
         |  |        CLUSTER FABRIC / NOC (10600 x 600)              |  |
         |  +----------+----------+----------+----------+------------+  |
         |  | MICRO-MMU|PERIPHER- |MEM CTRL  | I/O & TEST|            |  |
         |  | 1600x1600| ALS 3200 | 2600x1600| 2600x1600 |            |  |
         |  |          |  x1600   |          |           |            |  |
         |  +----------+----------+----------+-----------+------------+  |
         |  |       RAM 0 - 16 MiB      |       RAM 1 - 16 MiB       |  |
         |  |       5200 x 1900         |       5200 x 1900          |  |
         |  +---------------------------+----------------------------+  |
         |  |       RAM 2 - 16 MiB      |       RAM 3 - 16 MiB       |  |
         |  |       5200 x 1900         |       5200 x 1900          |  |
 y=700   |  +---------------------------+----------------------------+  |
 y=0     +--------------------------------------------------------------+
```

### Block table

| Block | Category | x | y | Width | Height | Area | Contents |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| P-core 0 / 1 | `pcore` | 700 / 3600 | 7500 | 2700 | 3600 | 9.72 mm² each | Fetch/PC, decode/issue, 4-strand RF (4 macros), INT ALU/shifts, MUL/DIV, LSU, SIMD/CRC32C, trap/ASR/MMU I/F, clock/power |
| E-core 0 / 1 | `ecore` | 6500 / 8100 | 7500 | 1400 | 3600 | 5.04 mm² each | Fetch/decode/issue, 2-strand RF (2 macros), INT ALU + MUL/DIV, LSU/SIMD/CRC32C, trap/ASR/MMU I/F, clock/power |
| Clock, reset & PMU | `system` | 9700 | 7500 | 1600 | 3600 | 5.76 mm² | Reset/boot, clock/PLL, power/DVFS, PMU/energy counters |
| Cluster fabric / NoC | `fabric` | 700 | 6700 | 10600 | 600 | 6.36 mm² | 4 lanes, central spine, 8 crossbar nodes, links to 9 blocks |
| Micro-MMU | `mmu` | 700 | 4900 | 1600 | 1600 | 2.56 mm² | 4-entry Micro-MMU, root PTE walk, fault / ASR registers |
| Peripherals | `periph` | 2500 | 4900 | 3200 | 1600 | 5.12 mm² | MMIO bridge, UART0, TIMER0, SYSINFO, GPIO, FINISHER |
| Memory controller | `memctrl` | 5900 | 4900 | 2600 | 1600 | 4.16 mm² | Cluster port/arbiter, address decode, RAM control |
| I/O & test | `iotest` | 8700 | 4900 | 2600 | 1600 | 4.16 mm² | Pad mux / I/O control, JTAG TAP, RAM BIST/scan (physical-only support) |
| RAM 0 / 1 | `ram` | 700 / 6100 | 2800 | 5200 | 1900 | 9.88 mm² each | 8 × 2 MiB banks (16 MiB) |
| RAM 2 / 3 | `ram` | 700 / 6100 | 700 | 5200 | 1900 | 9.88 mm² each | 8 × 2 MiB banks (16 MiB) |

### Subblock detail

- **P-core:** `Fetch / PC`, `Decode / issue`, `Strand RF` (4 × `THMB_RF_MACRO`
  leaves), `INT ALU / shifts`, `MUL / DIV`, `LSU`, `SIMD / CRC32C`,
  `Trap / ASR / MMU I/F`, `Clock / power`.
- **E-core:** `Fetch / decode / issue`, `Strand RF` (2 × `THMB_RF_SMALL`
  leaves), `INT ALU` + `MUL / DIV`, `LSU / SIMD` + `CRC32C`,
  `Trap / ASR / MMU I/F`, `Clock / power`.
- **RAM bank (`THMB_SRAM_BANK`, 1200 × 800 µm):** 2 × 2 bit-cell sub-arrays
  wrapped by row-decode (60 µm), column-mux (70 µm), control (70 µm) and I/O
  (60 µm) strips. Each slice places 4 × 2 banks with 50 µm channels.
  The 64 MiB memory is placed on-die as four 16 MiB slices for this floorplan;
  the emulator models 64 MiB of flat RAM with no DRAM PHY.
- **Register-file macros:** `THMB_RF_MACRO` (800 × 420 µm) holds 2 × 4
  sub-arrays; `THMB_RF_SMALL` (440 × 820 µm) holds 2 × 2 sub-arrays. They are
  abstract macro drawings, not compiled SRAM instances.
- **Standard-cell tiles (`THMB_STD_TILE`, 100 × 20 µm):** two illustrative
  7 µm cell rows plus local power rails; tiled through all logic subblocks.
- **Peripherals:** the block positions and subblocks mirror the emulator's
  MMIO devices: `UART0` (`0x1000_0000`), `SYSINFO` (`0x1000_0800`), `TIMER0`
  (`0x1000_1000`), `GPIO` (`0x1000_3000`), `FINISHER` (`0x1000_FF00`) and the
  PMU/DVFS block in the system area (`0x1000_2000` registers).
- **Connections:** nine vertical fabric connectors (5 up to the P/E/SYS blocks
  and 4 down to MMU/peripherals/memory controller/I/O & test) and a memory
  channel network from the memory controller to all four RAM slices.
  All 25 connector/channel endpoints have port markers on layer 30.
- **Physical-only blocks:** `I/O & test` (pad mux, JTAG TAP, RAM BIST/scan) and
  the pad ring are physical support not present in the `t2emu` model.

## Pad ring

72 pads sit at 300 µm from each die edge (cell centers), with 160 × 160 µm pad
cells on a 600 µm pitch: 18 pads per side, numbered clockwise from 1 at the
bottom-left. The pin map is in `thingmabob.die.json` under `pads.nets`.

| Side | Pins | Nets (examples) |
| --- | --- | --- |
| Bottom | 1–18 | `VSS`, `VDD_IO`, `UART0_TX/RX/CTS_N/RTS_N`, `GPIO0`–`GPIO7`, `VDD_MEM` |
| Right | 19–36 | `VDD_MEM`, `RAM_BIST0`–`RAM_BIST3`, `SCAN_EN/IN/OUT/CLK`, `VDD_CORE`, `VDD_IO` |
| Top | 37–54 | `VDD_CORE`, `VDD_MEM`, `VDD_IO`, `VDD_PLL`, `VSS` |
| Left | 55–72 | `CLK_REF_P/N`, `PLL_LOCK`, `RESET_N`, `TEST_MODE`, `JTAG_TCK/TMS/TDI/TDO/TRST_N`, `VDD_CORE`, `VDD_IO`, `VSS` |

Power distribution: 21 VDD pads (`VDD_CORE`, `VDD_IO`, `VDD_MEM`, `VDD_PLL`)
and 21 VSS pads, plus 30 signal/test pads. The die also has a 40 µm seal ring,
three concentric core power rings and a 13 × 13 core power mesh.

## GDSII structures and layer map

Structures: `THMB_STD_TILE`, `THMB_RF_MACRO`, `THMB_RF_SMALL`,
`THMB_SRAM_BANK`, `THMB_FABRIC_NODE`, `THMB_PAD_SIG`, `THMB_PAD_PWR`,
`THMB_ALIGN`, and top cell `THINGMABOB_DIE`.

| Layer | Datatype | Name | Contents |
| ---: | ---: | --- | --- |
| 0 | 0 | DIE OUTLINE | 12 mm × 12 mm die edge |
| 10 | 0 | CORE BOUNDARY | Core region outline (640–11,360 µm) |
| 20 | 0 | BLOCK OUTLINE | Top-level block frames (14 blocks × 4 rectangles) |
| 21 | 0 | STD-CELL FILL | `THMB_STD_TILE` cell-row geometry |
| 22 | 0 | SRAM / RF ARRAY | Bit-cell / register-file sub-arrays |
| 23 | 0 | MACRO DETAIL | Subblock outlines, RF/SRAM periphery and wordline stripes |
| 24 | 0 | POWER GRID / RING | Tile rails, three core rings, 13 × 13 core mesh |
| 25 | 0 | INTERCONNECT | Fabric lanes/nodes, connectors, memory channels |
| 30 | 0 | PORT / PIN | 25 block/fabric/channel port markers |
| 40 | 0 | SEAL RING | Die seal ring (40 µm wide) |
| 41 | 0 | PAD OPENING | 72 pad openings |
| 42 | 0 | PAD METAL | 72 pad metal shapes (signal and power variants) |
| 50 | 0 | ALIGNMENT MARK | Four corner fiducial crosses |
| 60 | 0 | TEXT LABEL | 229 labels: blocks, subblocks, pads, die ID |

These layer numbers are **project-defined drawing layers**, not a foundry
process layer stack (no metal/via/poly/diffusion mapping is implied).

## Generate and check

```bash
make die          # regenerate die/thingmabob.gds, .svg and .die.json
make die-check    # validate the existing files; never regenerates them
```

Direct commands:

```bash
python3 tools/gen_die.py --out-dir die
python3 tests/die_check.py die
```

The generator is deterministic (fixed GDSII timestamps and sorted output
ordering) and uses only the Python 3 standard library. `make die-check` does
not depend on `make die`: it validates the files currently on disk and exits
nonzero on corrupt or stale artifacts instead of silently rebuilding them.

`tests/die_check.py` parses the GDSII binary independently of the generator.
It checks:

- record framing, even lengths, data types, payload sizes, ENDLIB and no
  trailing bytes;
- library name `THINGMABOB_THMB1000`, version 600, and `UNITS` = 0.001 µm /
  1 nm decoded from the GDSII base-16 real format;
- nine exact structures, resolved SREFs, recursive bounding boxes inside the
  die, top bounding box exactly 0–12,000,000 DBU, closed boundaries and
  expected layer/datatype set;
- 16,804 SREFs with manifest-derived types and origins: every pad (including
  signal vs power/ground leaf type), 32 SRAM banks, 12 RF macro leaves, 8 fabric
  nodes and 4 align marks must sit at its exact expected location;
- 16,676 standard-cell tile SREFs at the exact grid origins derived from every
  logic subblock in the manifest (plus the manifest count);
- top-level geometry rebuilt from the manifest and compared exactly:
  56 layer-20 block-frame rectangles, 324 layer-23 subblock-frame rectangles,
  30 layer-25 fabric/connector/bus rectangles (including the 7 memory-bus
  segments) and 25 layer-30 port markers;
- 14 blocks / 81 subblocks inside the 10.6 mm block field with no overlaps;
  area sums (97.16 mm² placed, 15.20 mm² channels, 39.52 mm² RAM, 29.52 mm²
  CPU, 28.12 mm² other logic);
- 72-pad map: clockwise pin order, 600 µm pitch, 18 per side, 42 power/ground
  and 30 unique signal nets;
- all required block, subblock and pad labels in the GDS text layer;
- SVG XML well-formedness, fixed viewBox, no script/external links, all pad
  labels and block titles, required status text, and unique IDs.

Observed output:

```text
PASS  GDSII stream: THINGMABOB_THMB1000 v600, 9 structures, 71,827 records, 690,226 bytes, units 0.001 um / 1 nm
PASS  Floorplan: 14 blocks, 81 subblocks, 72 pads, 97.16 mm2 placed, 15.20 mm2 channels, no overlaps
PASS  GDS hierarchy: 16,804 SREFs (16,676 tiles, 32 SRAM banks, 12 RF macros, 72 pads, 8 fabric nodes, 4 align marks)
PASS  SVG preview and manifest match: 339 text elements, 1003 SVG elements, 229 GDS labels
```

The checker was also tested on corrupted copies: a garbage GDS file, a moved
`THMB_SRAM_BANK` SREF (+3 mm in x), and swapped signal/power pad leaves all
fail. A corrupt GDS stays untouched when `make die-check` fails.

The SVG preview was also opened in a browser during verification; the
rendered layout had no text outside the 1800 × 1450 canvas, no overlapping text
boxes and no right-panel overflow.

**Not verified:** no commercial or open-source EDA layout viewer (KLayout,
Magic, Calibre, etc.) is installed in this workspace, so the stream has not
been opened in such a tool. There is no DRC, LVS, ERC, antenna, timing,
power-integrity or IR-drop analysis, no extraction, and no silicon. To view the
layout visually, open `die/thingmabob.gds` in any GDSII viewer and
`die/thingmabob.svg` in a browser.

## Limits

- **Not physical design.** No synthesis, placement, routing, clock tree,
  power grid signoff or pad-frame electrical design was done. The geometry is
  an architectural drawing generated from the specification.
- **No process data.** The 12 × 12 mm size, cell areas, macro dimensions,
  pad ring and layer map are plausible-looking but illustrative. No process
  node, voltage, frequency or foundry rule deck is implied.
- **Target specification, not the RTL prototype.** The map shows 2 P-cores +
  2 E-cores and 64 MiB RAM. The RTL prototype is one 4-strand P-core with
  64 KiB testbench RAM, no MMU, no traps/privilege and no fabric/peripherals.
- **Abstract interiors.** Standard-cell tiles, register-file macros and SRAM
  banks are simplified drawings, not placed gate-level layouts or compiled
  memory macros. The `I/O & test` block is physical-only support.
- **No signoff.** This file must not be used for fabrication.
