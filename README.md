# Snapmaker U1-X12

**Eight or twelve independent toolheads on one Snapmaker U1.**  
Designed and developed by Eric Nelson (Sidecar).

> **Project status** — The X12 prototype is running on physical U1 hardware. I’m preparing the first public engineering preview. This repository currently contains the project overview and licensing information. The build files and installers are still in preparation.

## How it works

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

## Building one

This is an advanced DIY project. Expect mechanical assembly, custom wiring, soldering, firmware installation and calibration. The two prototype docks demonstrate different ways to build the same six-conductor presence harness. Dock 2 uses a custom breakout PCB. Dock 3 uses pre-crimped JST-GH pigtails and soldered splices, so you can build it without fabricating a PCB.

The first release will focus on the Performance hardware used in the X12 prototype. Planned release files include CAD and printable parts, a bill of materials, wiring diagrams, assembly instructions, firmware modifications and touchscreen source code.

## Licensing

Original project materials use [GPL-3.0 for software and firmware](https://www.gnu.org/licenses/gpl-3.0.html), [CERN-OHL-S-2.0 for hardware designs](https://spdx.org/licenses/CERN-OHL-S-2.0.html) and [CC BY-SA 4.0 for documentation](https://creativecommons.org/licenses/by-sa/4.0/). Third-party materials retain their own licenses.

U1-X12 is an independent community project by Eric Nelson.
