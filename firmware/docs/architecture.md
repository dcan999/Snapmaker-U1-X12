# Architecture and verification

## Trace a tool change

The screen uses T1–T12. Firmware indexes are 0–11. A physical head, a USB slot and a dock seat are distinct identities.

| Screen | Firmware | MCU | CAN lift nodes, left and right |
| --- | --- | --- | --- |
| T1–T4 | 0–3 | e0–e3 | Stock dock |
| T5–T8 | 4–7 | aux0–aux3 | 7, 8 |
| T9–T12 | 8–11 | aux4–aux7 | 5, 6 |

Start at `u1x8_ui_motion.py`, which registers the native dock implementation from `u1x12_dock2_native.py`. Follow print handling into `u1x12_print_demo.py` and coordinate transforms into `u1x12_print_frame.py`. The kiosk's `print_dock_worker.py` and `can_dock_motion.py` handle the CAN side. The older U1X8 and Dock 2 names remain because imports, Klipper object names and runtime checks depend on them.

The manual endpoint check lives in `dock_control.py.in`. A paired manual move checks fresh feedback and skew before treating an endpoint as reached. A move outside tolerance falls through to the original controller when allowed. The test mocks that handoff and does not certify motion.

## Filament and display

The PA1 ADC probe supplies AUX filament presence. History by physical head distinguishes insertion from a finished load. The stock service uses `u1x12_filament.py`. AUX handling also uses the kiosk. Inspect `dock_control.py.in` and `src/web/embedded/filament.js` together.

The base and served JavaScript have the same asset name but different contents. The managed kiosk supplies a route table and then replaces the filament service. Editing only the base bundle will miss that path. The older panel entry is retained for exact reconstruction. The builder compresses the original table, embeds the override separately and repacks the three helper modules with SHA-256 checks.

## Reproduction boundary

For maintainers with verified private identifiers, run the following offline in a disposable workspace.

```sh
python3 tools/build.py /private/identities.json build
```

The input is a JSON object with string fields `drive_5` through `drive_8` (decimal controller serials by CAN node), `ahub` and `ahub2` (16 hex digits each). Keep both input and output private. Syntax validation cannot establish hardware identity. The builder rejects existing output directories. Compression and Python representation can vary by runtime. Never bypass a deployment integrity check to accept a different build.

In the capture environment a private reconstruction matched all 29 kiosk files, 19 Klipper modules and 3 React distribution files byte for byte. This verifies extraction and repacking only. No fresh-install test or hardware operation was performed by this build.

## Before deployment

- Reconcile the editable React build with the captured base and managed route overrides. Audit embedded and vendor-derived code against the public repository's licenses.
- Reconcile the boot manager, worker integrity manifests, CAN initialization, controller firmware and vendor Klipper changes against the baseline. Recommission USB slots, drive identities, reference positions, offsets and sensor mappings on each machine.
- Keep the vendor printer configuration and saved calibration local. The 15 direct includes comprise the 13 reference fragments plus the local Fluidd and XYZ configuration. Fluidd contains extended tool macros. Inspect the macro targets before migrating them. Never copy the prototype's entire printer configuration.
- The captured printer also declares U1QP, PITB manual steppers, the preview and PA1 objects, and UI motion directly. U1QP is outside this source set. Determine whether it can be omitted on a clean U1. The PITB motion profile describes a separate stepper path. Its travel and velocities do not define the CAN dock settings. PC02 and Stock Mode compatibility code remain pending dependency review.
- Validate clean startup, stock fallback, tool mapping, interrupted operation, loss of sensor feedback and rollback on hardware. Publish the results separately from offline checks.
