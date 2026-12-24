# U1-X12 Performance firmware sources

The prototype runs Snapmaker U1 firmware `2.0.0.205_20260914173503` with twelve toolheads, two CAN lifts and a custom touchscreen. This prototype-tested v1.0.0 source release includes the base software and the Direct RC3 changes separately. It requires an already commissioned X12. A clean installation on a stock printer has not been verified.

**Direct RC3 can run older files marked `; X12 PRIME10 PREVIEW ONLY` as real jobs.** Keep archived exports off the printer. Read [Startup and direct printing](docs/startup-and-print.md) before using the Orca profile.

## Source layout

| Directory | Contents |
| --- | --- |
| [src/klipper/extras](src/klipper/extras) | Tool selection, offsets, dock motion, sensors, heating and the print state machine |
| [direct](direct) | RC3 virtual SD adapter, print planning, AUX parking, listener and boot changes |
| [src/kiosk](src/kiosk) and [src/drives](src/drives) | Display switching, touchscreen API, CAN worker and drive utilities |
| [src/web](src/web) | Captured React 1.3.25 assets and kiosk 0.2.12 overrides |
| [frontend](frontend/README.md) | Editable React reference. The compiled output differs from the printer assets. |
| [reference](reference) | Boot files and configuration examples with machine bindings removed |
| [mcu/ahub](mcu/ahub) | [AHUB firmware and DPM build inputs](docs/hardware.md) |
| [orca](orca) | Archived single-demo conversion tools |

See [Architecture](docs/architecture.md) for tool numbering, the base build and machine-specific dependencies. Device identities, calibration, printer backups and job files stay local.

## Offline checks

Run from this directory on Linux with Python 3.10 or later. Install Node.js 18 or later to include JavaScript syntax checks.

```sh
python3 -B -m unittest discover -s tests -v
```

The tests reconstruct the base files with synthetic IDs, check the Direct integration and exercise simulated dock feedback. They do not operate a printer.
