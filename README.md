# Snapmaker U1-X12

**Eight or twelve independent toolheads on one Snapmaker U1.**  
Designed and developed by Eric Nelson (Sidecar).

> **v1.0.0 Released · December 24, 2026**  
> This release includes the NEMA 23 mechanical assembly, bills of materials, wiring diagrams, OrcaSlicer printer profile and firmware source code. The complete system has successfully printed on the X12 prototype. Clean installation on a stock U1 remains unverified. Automated installers and detailed commissioning instructions are still in development.

[Browse the firmware source](firmware/) · [Download v1.0.0 (ZIP)](https://github.com/dcan999/Snapmaker-U1-X12/archive/refs/tags/v1.0.0.zip)

[Offline Preparation and Manual Installation Guide (Preliminary)](docs/manual-installation.md)

<p align="center">
  <a href="docs/images/front.webp"><img src="docs/images/front.webp" width="36%" alt="U1-X12 with filament spools on both sides"></a>
  <a href="docs/images/routing.webp"><img src="docs/images/routing.webp" width="36%" alt="Raised docks, cable chains and PTFE loops"></a>
</p>

[See the full build gallery and React touchscreen screenshots](docs/Gallery.md)

## Hardware files

| File | What it covers |
| --- | --- |
| [X12 assembly · STEP (ZIP)](hardware/cad/U1-X12-NEMA-23-V1.0.step.zip) | V1.0 assembly for the two-dock NEMA 23 build |
| [Bill of materials](docs/U1-X8-and-X12-BOM.md) · [Printable PDF](docs/U1-X8-and-X12-BOM.pdf) | X8 and X12 quantities, sourcing and fasteners |
| [Dock controller](docs/wiring/01-Dock-Controller.png) | Four sensors, toolhead hub, RP2040 and optional DPM |
| [24 V distribution](docs/wiring/02-24V-Power.png) | Toolhead and stepper power with or without monitoring |
| [USB and CAN](docs/wiring/03-USB-CAN.png) | USB hub connections and motor communication |

[Editable SVG diagrams and full-resolution PNGs](docs/wiring/)

**Before ordering parts**, check your available print area. The one-piece bezel needs 500 × 500 mm and the dock bracket needs 320 × 320 mm.

**My top priority is making every printed part fit on a stock U1. I’m working on split versions of the bezel, dock bracket and top plate and will have them ready in the next few days. If you want to start printing now, you can use the STEP assembly linked above to split the parts yourself in CAD.**

The X8 top plate is still in development. This release includes the X12 assembly only.

## OrcaSlicer printer profile

[Download the U1-X12 v1.0.0 printer profile](https://raw.githubusercontent.com/dcan999/Snapmaker-U1-X12/main/slicer/U1-X12-v1.0.0.orca_printer)

The bundle includes the Snapmaker U1-X12 printer preset for twelve 0.4 mm nozzles and a Generic PLA preset. It inherits the stock Snapmaker U1 0.4 mm preset. **Printing with this profile requires the X12 firmware.**

## How it works

![NEMA 23 assembly shown without the base printer](docs/X12-Assembly.png)

The U1 keeps its original four toolheads and docking system. Each additional dock lowers a bank of four genuine U1 toolheads into reach of the stock gantry, then lifts clear when the gantry needs to reach the row behind it. Each toolhead has its own extruder, hotend and filament path.

| Configuration | Factory toolheads | Additional docks | Total toolheads |
| --- | ---: | ---: | ---: |
| U1-X8 | 4 | 1 | 8 |
| U1-X12 | 4 | 2 | 12 |

Both configurations use a replacement upper bezel that mounts directly to the printer’s steel frame. The expansion has its own 24 V supply and connects to the U1 through a single USB cable.

## Inside the X12 prototype

- Each added dock uses the factory docking bar, presence sensors and nozzle cleaning hardware. The sensors let the controller check which positions are occupied.
- Two belt-driven linear actuators move each dock. The Performance build uses closed-loop NEMA 23 motors with encoders, brakes and CAN communication.
- Klipper extensions coordinate dock motion and tool changes. Automatic mapping matches the additional toolheads to their presence sensors.
- A custom React interface on the U1 touchscreen provides tool controls, calibration and diagnostics. The original interface remains accessible.
- An optional dual-channel power monitor tracks the toolheads and dock steppers separately.

| All twelve toolheads | Hardware diagnostics |
| :---: | :---: |
| [![All twelve toolheads](docs/images/toolheads.webp)](docs/images/toolheads.webp) | [![Hardware diagnostics](docs/images/diagnostics.webp)](docs/images/diagnostics.webp) |

[More touchscreen views](docs/Gallery.md#react-touchscreen) · [Control box and presence wiring](docs/Gallery.md#control-box-and-presence-wiring)

## Firmware roadmap

The initial v1.0.0 release uses a modular extension of the existing Snapmaker Klipper firmware to support twelve independent toolheads and two additional motorized docks.

A firmware refactor is planned to integrate twelve-tool management directly into the native tool-selection, motion, thermal management and print lifecycle routines. This will consolidate the current compatibility layers, reduce architectural complexity and improve long-term maintainability.

The goal is for the U1-X12 to operate as a native twelve-tool printer, with a standard slicer-to-printer workflow.

## Building one

This is an advanced DIY project. Expect mechanical assembly, custom wiring, soldering, firmware installation and calibration. The two prototype docks demonstrate different ways to build the same six-conductor presence harness. Dock 2 uses a custom breakout PCB. Dock 3 uses pre-crimped JST-GH pigtails and soldered splices, so you can build it without fabricating a PCB.

The current build uses closed-loop NEMA 23 motors. Lower-cost motion options are planned.

## Licensing

Original project materials use [GPL-3.0 for software and firmware](https://www.gnu.org/licenses/gpl-3.0.html), [CERN-OHL-S-2.0 for hardware designs](https://spdx.org/licenses/CERN-OHL-S-2.0.html) and [CC BY-SA 4.0 for documentation](https://creativecommons.org/licenses/by-sa/4.0/). Third-party materials retain their own licenses.

U1-X12 is an independent community project by Eric Nelson.
