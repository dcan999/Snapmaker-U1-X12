# Startup and direct printing

## Which files run through X12?

The v1.0.0 Orca preset places `;X12:REQUEST=1` on its own line before `PRINT_START`. The RC3 virtual SD adapter checks the first 64 KiB for a complete marker line.

**The legacy marker `; X12 PRIME10 PREVIEW ONLY` also requests a real print.** Either marker can activate X12 with an ordinary filename. Use exactly one. A Sidecar comment alone leaves the job on the normal path. The reserved `X12_DIRECT_` prefix without a marker causes an error.

## Supported jobs

RC3 handles a specific Prime10 PLA sequence from OrcaSlicer 2.5.2. A valid header alone cannot establish compatibility.

- The file must be at most 1 MiB, use UTF-8 and end with a newline. Resume and power-loss recovery are unsupported.
- Start on screen T1, include at least one AUX change and finish on T1 or T5–T12. G-code tool numbers start at zero.
- Use the matching 220 °C nozzle and 55 °C bed startup, relative extrusion and 10 mm recovery. Keep stock mapping for the first four tools. Disable automatic end unload and flow calibration.
- Before an attended run, verify homing, both docks UP, an empty carriage, seated heads, filament state and clear travel. Monitor startup, changes and parking. Preflight cannot detect a physical obstruction or verify loading.

## Source integration

The [base builder](../tools/build.py) reconstructs the printer files before the Direct integration. The following changes describe the prototype. The repository does not install them on a printer.

1. [assemble.integrate](../direct/assemble.py) takes the base `u1x12_print_demo.py` text and returns the module with the SD hook and socket selection. The [x12_direct](../direct/x12_direct) package sits beside that module in Klipper extras. [check.py](../direct/check.py) records the original machine's base hashes.
2. [S98x12direct](../direct/S98x12direct) starts [broker.py](../direct/broker.py) from `/userdata/x12-direct`. The [RC2 startup fallback](../direct/boot-start.patch) remains in RC3. It checks for a listener after the UI files become available. The broker accepts one session at a time on `/run/u1x12-direct/job.sock` and uses the kiosk CAN worker.
3. [sd_bridge.py](../direct/x12_direct/sd_bridge.py) applies the [planner](../direct/x12_direct/router.py) edits in memory and checks each line against the original file. T1 uses the normal X12 finish. An [AUX finish](../direct/x12_direct/terminal.py) parks the head, verifies both lifts UP and presents the bed without an extra pickup, unload or retract.

## Base startup checks

The captured launcher checks 25 runtime files and the S99u1x8ui service. The gesture is a three-second hold at bottom center. Different device identities change the checksums. Keep each printer's bindings and boot qualification local.

Run `python3 tools/check_boot.py --capture PATH` against the base reconstruction with the original bindings. On an existing installation, `python3 tools/check_boot.py --live` reads the runtime files and reports the S90lmd launch hook, overlay and disable markers, and saved qualification. Neither check tests a cold boot or verifies the Direct listener.
