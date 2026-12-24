# X8 and X12 bill of materials

**NEMA 23 build · Hardware preview · 24 December 2026**

Choose one column throughout. **X8** adds one four-tool dock to a stock Snapmaker U1. **X12** adds two. Both builds use one control box. All quantities are totals for the selected build, so the X12 column already includes both docks.

> **Check your available print area before ordering parts.** The one-piece bezel requires **500 × 500 mm**. A split version is in development. The one-piece dock bracket requires **320 × 320 mm**. The one-piece X12 top plate measures approximately **429 × 228 × 41 mm** in the assembly.

> **Sourcing and lead times**
>
> Many of the parts linked on Amazon may cost less on AliExpress if you can allow more time for delivery. Match the specifications and pack sizes, then compare totals including shipping.
>
> **FUYU FPB30 actuators** are available on Amazon or directly from FUYU through Alibaba. When sourcing this build, the Amazon price was about $50 higher. Request a quote for the 400 mm version without a stepper motor.

> **Ordering from Snapmaker**
>
> The **Toolhead Hub Board**, **Docking Bar** and **Mainboard-USB HUB 16p Cable** are currently available only by emailing Snapmaker for a quote.

## Print materials and quantities

Buy **2 kg** of filament for either build. The X8 should leave some spare. The X12 uses most of the 2 kg. If you have a top cover for your U1, **PET-GF** is suggested. Otherwise, **HT-PLA-GF** is an alternative.

| Printed pieces | X8 | X12 |
|---|---:|---:|
| Bezel | 1 | 1 |
| Control box | 5 | 5 |
| Docks | 17 | 34 |
| Top plate | Pending | 1 |
| **Current printed pieces** | **23 + pending plate** | **41** |

**Top plate.** X12 uses one deep top plate across both docks. A split version is planned. X8 needs a separate, shallower design that is still pending. The X8 count excludes that plate. The totals use the current one-piece designs and exclude optional lettering. The lettering can be integrated flush into the plate print.

## Shared bezel and mounting hardware

| Part | X8 | X12 | Notes |
|---|---:|---:|---|
| `Bezel` | 1 | 1 | Print once per printer. The current design is one piece and requires a 500 × 500 mm build area. |
| M3 × 18 mm low-profile SHCS | 16 | 16 | Fasten the bezel to the U1 frame · [Amazon](https://www.amazon.com/dp/B0H488Z96T?th=1) |

A split bezel is in development. The quantities and build area above apply to the one-piece version.

## 1. Control Box

Use one toolhead hub board and one RP2040 per auxiliary dock. Both builds share the same control box design.

| Part | X8 | X12 | Notes |
|---|---:|---:|---|
| Auxiliary power supply | 1 | 1 | 24 V DC, 25 A. Includes mains cord and built-in switch · [Amazon](https://www.amazon.com/dp/B0DJQG2JX3?th=1) |
| USB expansion hub | 1 | 1 | Seven ports · [Amazon](https://www.amazon.com/dp/B08HMY9QX8) |
| Host USB cable | 1 | 1 | Use one USB-A female to USB-A male extension between the printer and hub. The build used this [Amazon 2-pack](https://www.amazon.com/dp/B0DJ2T18CP). A single cable of the same length also works. |
| Snapmaker U1 toolhead hub board | 1 | 2 | One per dock. |
| Snapmaker Mainboard-USB HUB 16p Cable | 1 | 1 | Cut one cable in half. Use one half per hub board. X8 leaves one spare half. X12 uses both halves. |
| RP2040 auxiliary controller | 1 | 2 | Hub enable and presence sensing. Secure each board with a dab of black cyanoacrylate (CA) glue · [Amazon](https://www.amazon.com/dp/B09NNVNW7M) |
| UCAN USB-to-CAN adapter | 1 | 1 | One adapter serves all NEMA 23 drives · [Amazon](https://www.amazon.com/dp/B0BPY5HY6C) |
| DPM V2 (optional) | 1 if fitted | 1 if fitted | CH1 measures toolheads. CH2 measures dock steppers. One DPM covers either build. |
| JST-PH 4P pre-crimped pigtails (10-pack) | 1 pack | 1 pack | One pigtail per dock for the 24 V connection to the power supply or optional DPM. One [Amazon kit with pre-crimped wires](https://www.amazon.com/dp/B0CCS5XY2Z) covers both docks. |
| 22 AWG 6-conductor cable (6C), 10 ft | 1 piece | 1 piece | One 10 ft piece covers all four steppers. Cut to fit 2 runs for X8 or 4 runs for X12. [Amazon](https://www.amazon.com/dp/B0B943RYK1?th=1) |
| Presence sensor wiring | 1 | 1 | One [Amazon purchase](https://www.amazon.com/dp/B0DL9RYRVM?th=1) covers both docks. See the harness note below. |
| JST-GH 3P pigtails for the hand-wired harness | 4 | 8 | One connector per sensor. [Hiteuoms pre-crimped kit on Amazon](https://www.amazon.com/dp/B0HF5HPS75). Quantities are individual pigtails. |
| Straight USB-A to USB-C, 1 ft · [Amazon](https://www.amazon.com/dp/B083V22Q63) | 1 pack | 2 packs | Two cables per pack. X8 uses two cables. X12 uses three, leaving one spare. |
| 90° USB-A to USB-C · [Amazon](https://www.amazon.com/dp/B0CLXZHC5R) | 1 pack | 1 pack | Two cables per pack. X8 uses one cable. X12 uses both. |
| Black CA glue | As needed | As needed | RP2040 mounting. |
| Solder and heat-shrink tubing | As needed | As needed | Individual splice insulation and larger outer sleeves for the harnesses. |

### Control box hardware

| Part | X8 | X12 | Use |
|---|---:|---:|---|
| M2 × 6 mm flat-head self-tapping screw for plastic | 18 | 18 | Combined total for the PSU cover and control box cover. |
| M2 × 6 mm self-tapping screw for plastic | 4 | 4 | UCAN mounting. |
| M2.5 × 5 mm low-profile SHCS | 8 | 16 | 8 per Snapmaker U1 toolhead hub board · [Amazon](https://www.amazon.com/dp/B0H488Z96T?th=1) |
| M3 × 10 mm low-profile SHCS | 4 | 4 | Control box mounting · [Amazon](https://www.amazon.com/dp/B0H488Z96T?th=1) |
| M4 × 8 mm low-profile SHCS | 4 | 4 | PSU mounting · [Amazon](https://www.amazon.com/dp/B0H488Z96T?th=1) |
| M3 × 4 × 5 mm heat-set insert | 4 | 4 | [Amazon bulk pack](https://www.amazon.com/dp/B0CLKCQ2SH?th=1) |

### Stepper wiring

Each UIM5756CMB includes a 20 AWG two-conductor power pigtail and a separate six-conductor CAN and I/O pigtail. The prototype combines both into one 22 AWG six-conductor cable per motor. The listed cabling covers the 24 V wiring.

| Connection | 22 AWG conductors per motor |
|---|---:|
| +24 V | 2 in parallel |
| Power return | 2 in parallel |
| CAN H | 1 |
| CAN L | 1 |

The prototype uses offset cuts and soldered joints under a larger heat-shrink sleeve. Insulate each joint and each trimmed, unused I/O lead separately before covering the bundle. The prototype has no added CAN termination resistors and no separate external fuse. These details describe the build. Electrical protection and termination have not been independently verified.

**Possible rear routing change.** The rear motor pigtails reach the control box directly. Routing them separately would require modifying the cable entry slots. The front motors still need extensions. The quantities above assume the current single-cable routing.

**Connector assembly**

Use pre-crimped pigtails for both the JST-PH 4P power connections and the JST-GH 3P presence sensors. Splice the leads into the harness. No connector crimper is required.

**Presence sensor harness**

Dock 2 uses an optional breakout PCB. Dock 3 uses soldered JST-GH pigtails. Both share 3.3 V and ground across four sensors and carry four separate outputs back to the XIAO. Allow three pre-crimped leads per housing (12 leads for X8 or 24 for X12). Verify the pigtail pinout before connecting power. See the [dock controller diagram](wiring/01-Dock-Controller.png).

### Printed parts

| CAD name | X8 | X12 |
|---|---:|---:|
| `ControlBox` | 1 | 1 |
| `ControlBoxCover` | 1 | 1 |
| `PSCover` | 1 | 1 |
| `ControlBoxBracket` | 2 | 2 |
| **Total printed pieces** | 5 | 5 |

## 2. Dock

### Purchased parts

Quantities count packages where a pack size is shown. Each dock requires two Snapmaker toolhead USB cable two-packs plus two packs of Panel Mount USB cables (eight cables total per dock).

| Part | X8 | X12 |
|---|---:|---:|
| FUYU FPB30 actuator, 400 mm, without stepper motor | 2 | 4 |
| UIRobot UIM5756CMB NEMA 23 closed-loop stepper motor · [Amazon](https://www.amazon.com/dp/B0CNRKYQVF) | 2 | 4 |
| Snapmaker Left Toolhead | 1 | 2 |
| Snapmaker Right Toolhead | 3 | 6 |
| Snapmaker Docking Bar (four presence sensors preinstalled) | 1 | 2 |
| Snapmaker Nozzle Cleaning Brushes & Parking Pads Kit | 1 | 2 |
| Snapmaker Toolhead Thick Filament Tube, 6 mm (4-pack) | 1 | 2 |
| 4 mm PTFE tube, holder to spool · [Amazon](https://www.amazon.com/dp/B0F193XWPF) | ~0.8 m | ~1.6 m |
| Snapmaker Toolhead USB Cable (2-pack) | 2 | 4 |
| Panel Mount USB cables (2-pack) · [Amazon](https://www.amazon.com/dp/B086W5TSZB?th=1) | 2 | 4 |
| 8 mm to 8 mm shaft coupling · [Amazon](https://www.amazon.com/dp/B0DGPPKHPZ?th=1) | 2 | 4 |
| 7 × 7 mm cable chain · [Amazon](https://www.amazon.com/dp/B07QVKL9VL?th=1) | 1 | 2 |
| Bwintech 4 mm to 6 mm pneumatic straight reducing push-to-connect adapter (4-pack) · [Amazon](https://www.amazon.com/dp/B0CFXD9S12) | 1 | 2 |

**Dock preparation**

- **Actuators.** The current build requires full disassembly for drilling and tapping. Reorient the drives during reassembly. If FUYU supplies pre-drilled and tapped units in the future, order one of each opposing orientation per dock.
- **Filament path.** Allow about 200 mm of 4 mm PTFE per additional toolhead between the holder and spool. This is separate from the 6 mm Snapmaker tube.
- **Presence sensors.** The docking bar includes all four sensors. The 7 × 7 mm cable chain supports the moving sensor cable. The prototype uses no separate strain-relief hardware.

### Fasteners

**Use standard-height socket head cap screws (SHCS) for M4 × 12 mm only.** All M3 screws and the M4 × 10 mm screws require low-profile heads.

Use [these low-profile SHCS on Amazon](https://www.amazon.com/dp/B0H488Z96T?th=1) as the reference for the seven low-profile dock sizes. If sourcing elsewhere, match the head height and diameter as well as the thread and length.

| Screw size | Head type | X8 | X12 |
|---|---|---:|---:|
| M3 × 5 mm | Low-profile SHCS | 14 | 28 |
| M3 × 8 mm | Low-profile SHCS | 8 | 16 |
| M3 × 10 mm | Low-profile SHCS | 4 | 8 |
| M3 × 14 mm | Low-profile SHCS | 24 | 48 |
| M3 × 16 mm | Low-profile SHCS | 8 | 16 |
| M3 × 20 mm | Low-profile SHCS | 4 | 8 |
| M4 × 10 mm | Low-profile SHCS | 8 | 16 |
| M4 × 12 mm | **Standard SHCS** | 12 | 24 |
| **Total screws** | | 82 | 164 |

### Heat-set inserts

Each dock requires 28 M3 and 8 M4 inserts. Quantities below are in pieces.

| Insert | X8 | X12 | Source |
|---|---:|---:|---|
| M3 × 4 × 5 mm heat-set insert | 28 | 56 | [Amazon bulk pack](https://www.amazon.com/dp/B0CLKCQ2SH?th=1) |
| M4 × 4 × 6 mm heat-set insert | 8 | 16 | [Amazon bulk pack](https://www.amazon.com/dp/B0DRFXJ7RR?th=1) |
| **Total inserts** | **36** | **72** | |

### Printed parts

| CAD name | X8 | X12 |
|---|---:|---:|
| `Front Mount R` | 1 | 2 |
| `Front Mount L` | 1 | 2 |
| `Rear Mount R` | 1 | 2 |
| `Rear Mount L` | 1 | 2 |
| `Nema17to23Adapter` | 2 | 4 |
| `FilamentHolderBody R` | 1 | 2 |
| `FilamentHolderBody L` | 1 | 2 |
| `FilamentHolderCap` | 2 | 4 |
| `DockBracket`\* | 1 | 2 |
| `OBL` | 1 | 2 |
| `OBR` | 3 | 6 |
| `PTFESliderR` | 1 | 2 |
| `PTFESliderL` | 1 | 2 |
| **Total printed pieces** | 17 | 34 |

\* The one-piece dock bracket requires a minimum build area of **320 × 320 mm**. A three-piece design is in development. The two X12 dock brackets are functionally interchangeable and share one BOM entry.

## Consolidated fastener shopping list

These totals include the bezel, control box and docks. Count each item once.

| Fastener | X8 | X12 |
|---|---:|---:|
| M2 × 6 mm flat-head self-tapping screw for plastic | 18 | 18 |
| M2 × 6 mm self-tapping screw for plastic | 4 | 4 |
| M2.5 × 5 mm low-profile SHCS | 8 | 16 |
| M3 × 5 mm low-profile SHCS | 14 | 28 |
| M3 × 8 mm low-profile SHCS | 8 | 16 |
| M3 × 10 mm low-profile SHCS | 8 | 12 |
| M3 × 14 mm low-profile SHCS | 24 | 48 |
| M3 × 16 mm low-profile SHCS | 8 | 16 |
| M3 × 18 mm low-profile SHCS | 16 | 16 |
| M3 × 20 mm low-profile SHCS | 4 | 8 |
| M4 × 8 mm low-profile SHCS | 4 | 4 |
| M4 × 10 mm low-profile SHCS | 8 | 16 |
| M4 × 12 mm standard SHCS | 12 | 24 |
| **Total screws** | **136** | **226** |
| M3 × 4 × 5 mm heat-set insert | 32 | 60 |
| M4 × 4 × 6 mm heat-set insert | 8 | 16 |
| **Total inserts** | **40** | **76** |
