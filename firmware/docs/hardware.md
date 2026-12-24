# Controller firmware and CAN

The DPM firmware, build inputs and protocol dictionary come from the same revision as the [touchscreen source](../frontend/README.md).

The AHUB DPM 0.1.0 build script pins upstream U1 Klipper revision `bc271fb351f8c3ad84300e652e46fd93c53b9de1`. Both archived artifact hashes and the two host DPM command formats were verified. The firmware was neither rebuilt nor read back from either installed controller. Do not infer which board to flash from these files.

The extracted UCAN helper looks for the USB product `canable gs_usb` and checks 500000 bit/s. It can change interface state. The offline tests mock the bus. Hardware enumeration and startup still require verification.

The archived [Prime10 converter](../orca/prepare_demo.py) accepts one export. The input SHA-256 is `a8375377f0895a43aa9d09a2a5876a8aa9756921ee39f0348db2253ee7b07ed4`. Its 70-change output had SHA-256 `c5e1b36b1a258dc0ec551d2adac8b96cf7461c85786f393a1e45358ee0e0973e`. Neither file is distributed. See [Direct RC3](startup-and-print.md) for the current print path.
