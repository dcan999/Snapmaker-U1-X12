# U1-X12 build gallery

[Back to the project](../README.md) · [Control box and presence wiring](#control-box-and-presence-wiring) · [React touchscreen](#react-touchscreen)

Select any image for the full-size view.

## Docks and filament routing

| U1-X12 from the front | Raised docks from the rear |
| :---: | :---: |
| [![U1-X12 from the front](images/front.webp)](images/front.webp) | [![Raised docks from the rear](images/routing.webp)](images/routing.webp) |

From the front, one raised dock hides the other. The rear view shows both banks of four toolheads, the vertical cable chains and the loops of PTFE tubing above the stock toolheads.

| Left filament bank | Right filament bank |
| :---: | :---: |
| [![Left filament bank](images/left-spools.webp)](images/left-spools.webp) | [![Right filament bank](images/right-spools.webp)](images/right-spools.webp) |

Six spools sit on each side of the printer. Follow the tubes up to the fixed guides at the base of the actuators to see where the moving loops begin.

## Control box and presence wiring

| Open control box | Dock 2 sensor breakout |
| :---: | :---: |
| [![Open control box](images/control-box.webp)](images/control-box.webp) | [![Dock 2 sensor breakout](images/presence-board.webp)](images/presence-board.webp) |

**Power supply.** The prototype pictured here has a 24 V, 20 A supply. The [current BOM](U1-X8-and-X12-BOM.md) specifies 24 V, 25 A. The two toolhead hub boards sit above the supply, with five connections on the internal USB hub at lower right.

**Presence harness.** The small board on Dock 2 combines four sensor leads into one six-conductor cable. Dock 3 uses soldered splices and heat shrink instead. Both share 3.3 V and ground across the four sensors and carry four independent signals back to the RP2040. The breakout board is optional.

[Dock controller wiring](wiring/01-Dock-Controller.png) · [24 V distribution](wiring/02-24V-Power.png) · [USB and CAN](wiring/03-USB-CAN.png)

## Mechanical details

| Rear view of the CAD assembly | Docking bar and four cleaning brackets |
| :---: | :---: |
| [![Rear view of the CAD assembly](images/assembly.webp)](images/assembly.webp) | [![Docking bar and four cleaning brackets](images/dock-bar.webp)](images/dock-bar.webp) |

## React touchscreen

These screens show the development build running on the prototype. The [project README](../README.md) tracks software availability.

| Toolheads by dock | Consecutive filament loading |
| :---: | :---: |
| [![Toolheads by dock](images/toolheads.webp)](images/toolheads.webp) | [![Consecutive filament loading](images/load.webp)](images/load.webp) |

The toolhead screen groups T1–T4, T5–T8 and T9–T12 by dock. The load screen lets you select individual tools or queue all eligible tools in one pass.

| Completed print | Motion and extrusion controls |
| :---: | :---: |
| [![Completed print](images/print.webp)](images/print.webp) | [![Motion and extrusion controls](images/control.webp)](images/control.webp) |

| Settings and stock UI access | Maintenance and dock controls |
| :---: | :---: |
| [![Settings and stock UI access](images/settings.webp)](images/settings.webp) | [![Maintenance and dock controls](images/maintenance.webp)](images/maintenance.webp) |

### Diagnostics and power

| All 21 devices online | Live readings for T5–T12 |
| :---: | :---: |
| [![All 21 devices online](images/diagnostics.webp)](images/diagnostics.webp) | [![Live readings for T5–T12](images/presence.webp)](images/presence.webp) |

Diagnostics shows which devices are online. The presence screen answers a different question by showing which positions are occupied. An empty seat alone cannot confirm that the carriage picked up the toolhead.

| Dual Channel Power Monitor | Advanced maintenance tools |
| :---: | :---: |
| [![Dual Channel Power Monitor](images/power.webp)](images/power.webp) | [![Advanced maintenance tools](images/advanced.webp)](images/advanced.webp) |

The optional Dual Channel Power Monitor (DPM) measures the toolheads on channel 1 and the dock steppers on channel 2. The power screen shows current, peak readings and energy use for each channel.

### Dock setup and calibration

| Dock 2 homing and leveling | Saved XYZ offsets for all twelve tools |
| :---: | :---: |
| [![Dock 2 homing and leveling](images/dock-engineering.webp)](images/dock-engineering.webp) | [![Saved XYZ offsets for all twelve tools](images/offsets.webp)](images/offsets.webp) |

The engineering screen shows the left and right drives separately and includes the automatic Home/Level routine. The saved offsets are specific to this printer. Calibrate each toolhead on your own machine.
