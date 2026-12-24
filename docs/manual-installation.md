# Offline Preparation and Manual Installation Guide (Preliminary)

[U1-X12 Performance v1.0.0](../README.md) · [Firmware overview](../firmware/README.md) · [Preparation tool](../firmware/tools/prepare.py)

**A hardware print passed on the commissioned twelve-tool prototype. Clean installation on a stock U1 remains unverified.** Steps 1–4 run offline on your computer. Steps 5–8 describe what a firmware maintainer still needs to verify on each printer. The helper never connects to a printer, installs services or initiates motion.

## 1. Get the source and check prerequisites

Use the [main branch ZIP](https://github.com/dcan999/Snapmaker-U1-X12/archive/refs/heads/main.zip) and extract it. The original v1.0.0 release archive predates this helper. Keep the helper and source tree together.

Use Linux or WSL with Python 3.10 or later, Node.js 18 or later, GNU patch, sh and sha256sum. On WSL, work in your Linux home directory to keep local files private. Start in the extracted project root.

## 2. Run a demo without hardware IDs

```sh
cd firmware
python3 -B tools/prepare.py
```

The demo runs 11 regression tests, builds the kiosk, React assets and Klipper extensions, integrates Direct RC3 and applies the boot patch to a temporary copy. It checks Python and shell syntax, audits the boot files and discards the output.

| Result | Meaning |
| --- | --- |
| 11 tests pass and 63 files are prepared | Offline assembly completed. The count includes `react/u1x8-app.json` and excludes the checksum list itself. |
| 22 of 25 runtime hashes match in the demo | The synthetic IDs change `can_dock_motion.py`, `uirobot_four_drive.py` and `x12_setup.py`. Only these identity-dependent differences can produce a warning. |
| Unexpected checksum mismatch | Preparation stops. Check the source revision and restore an unmodified copy before retrying. |
| 25 of 25 match | The runtime files match the prototype manifest. The printer still needs local boot qualification. |

**A warning permits offline review only.** The helper never regenerates the trusted boot manifest. Do not bypass it or substitute the generated checksum list.

## 3. Identify the hardware

Record four distinct decimal drive serials by CAN node and two 16-digit hexadecimal RP2040 IDs. Keep them private. The drive serial is different from the node number.

| Physical dock | Screen tools | Firmware indexes | Left / right CAN nodes | RP2040 | Historical presence object |
| --- | --- | --- | --- | --- | --- |
| 1 | T1–T4 | 0–3 | Stock | Stock | Stock |
| 2 | T5–T8 | 4–7 | 7 / 8 | `AHub2` | `u1x8_presence Dock3` |
| 3 | T9–T12 | 8–11 | 5 / 6 | `ahub` | `u1x8_presence` |

**The historical object name Dock3 refers to physical Dock 2.** Enter the physical Dock 2 controller ID in `ahub2` and the physical Dock 3 ID in `ahub`. Trace each harness and check live seat readings against the [setup code](../firmware/src/kiosk/x12_setup.py.in), [AHub2 configuration](../firmware/reference/config/hardware.cfg.in) and [ahub configuration](../firmware/reference/config/u1x8_presence.cfg.in). Controller IDs alone cannot establish sensor order.

Confirm the UCAN interface, 500 kbit/s bus, hub paths and eight auxiliary toolhead identities. The [controller notes](../firmware/docs/hardware.md) describe the archived DPM build. Confirm the correct image for each board before flashing.

## 4. Prepare a private review directory

Continue in `firmware/`. Use a new directory outside the checkout. Replace all six placeholders in the copied JSON with verified values, keeping the quotation marks. Use your preferred text editor.

```sh
umask 077
mkdir -m 700 "$HOME/x12-local" &&
  cp -n tools/identities.example.json "$HOME/x12-local/identities.json"
```

After editing `$HOME/x12-local/identities.json`, run

```sh
python3 -B tools/prepare.py --ids "$HOME/x12-local/identities.json" --output "$HOME/x12-local/review"
```

After successful preparation, review the report and verify the local files.

```sh
(cd "$HOME/x12-local/review" && cat READ-FIRST.txt && sha256sum -c SHA256SUMS)
```

The helper refuses an existing output path. Keep both the input and output private. The checksum list detects changes since preparation. It does not establish hardware compatibility.

## 5. Reconcile the printer configuration

**Stop here for an uncommissioned U1.** Do not copy the review directory onto the printer. The remaining steps are a commissioning checklist. A complete installation and recovery procedure still needs validation.

The prototype ran Snapmaker U1 firmware `2.0.0.205_20260914173503`. Record the target revision, confirm recovery access and preserve a restorable backup of configuration, calibration, Klipper, UI and startup files.

- Compare `klipper/extras/` with `/home/lava/klipper/klippy/extras/`. Review the 13 [reference fragments](../firmware/reference/config/) alongside the local Fluidd and XYZ settings. Preserve the printer's stock configuration and resolve local device placeholders and macros individually.
- Review U1QP, PITB, PA1, UI motion, PC02 and Stock Mode dependencies against the [architecture notes](../firmware/docs/architecture.md). The separate PITB profile does not define CAN lift travel.
- **Verify the AUX USB map before printing.** The printer's `/userdata/u1x12-setup-v1/usb.json` must establish the following `inventory.slots` mapping for [u1x12_print_frame.py](../firmware/src/klipper/extras/u1x12_print_frame.py). Without that file, [u1dd_optional.py](../firmware/src/klipper/extras/u1dd_optional.py) uses a different fallback and AUX print validation fails.

| Screen tool | T5 | T6 | T7 | T8 | T9 | T10 | T11 | T12 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Firmware index | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 |
| Required USB slot | 7 | 6 | 5 | 4 | 9 | 8 | 11 | 10 |

Verify each physical tool against its actual USB connection. The table describes the expected result, not a complete configuration file.

## 6. Review the touchscreen and startup services

Native ARM64 runtime preparation tools and pinned dependencies are included. Existing-kit extraction passed offline checks. Fresh upstream rebuild and clean installation remain unverified.

[Native ARM64 runtime preparation instructions](../firmware/runtime/README.md) · No runtime binaries are included.

Compare `kiosk/` with `/userdata/u1x8-kiosk-v0.1.0/` and `react/` with the managed app under `/userdata/u1x8-apps/`. The kiosk adds route overrides to the base UI. Review `boot-review/` against `/oem/u1x8-boot/`, `/etc/init.d/S99u1x8ui` and the S90lmd hook. Resolve manifest differences and locally qualify cold startup, stock UI recovery and switching in both directions.

## 7. Verify Direct RC3 on the target

**All 12 target dependencies in [direct/check.py](../firmware/direct/check.py) still require verification.** These cover eight Klipper files, the local Fluidd configuration and three kiosk modules. The expected hashes describe the prototype baseline before Direct integration. The helper checks the base print module before integrating the hook. It cannot verify the target installation.

The prepared print module already contains the Direct hook. Check the adjacent `x12_direct` package, `direct/broker.py` against `/userdata/x12-direct/broker.py`, and `direct/S98x12direct` against `/etc/init.d/S98x12direct`. Verify service ownership, executable permissions, socket access and listener availability at `/run/u1x12-direct/job.sock` after reboot. See [startup and printing](../firmware/docs/startup-and-print.md).

## 8. Commission and verify

Once deployment and recovery have been independently qualified, confirm hardware enumeration, carriage state, sensor banks, homing prerequisites, drive directions, geometry and limits. Verify homing and leveling, presence mapping, supervised pickup and parking, local XYZ calibration and filament handling. Stop on conflicting feedback. Validate recovery before any print.

Use the [OrcaSlicer profile](../slicer/) only with the [supported attended Prime10 workflow](../firmware/docs/startup-and-print.md). **Legacy files marked `; X12 PRIME10 PREVIEW ONLY` can trigger real printing.** Keep them off the printer. Resume and power-loss recovery remain unsupported.
