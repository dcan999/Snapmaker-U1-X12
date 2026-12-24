"""Read-only X12 compatibility check. No commands are sent to Klipper."""
import hashlib
import json
from pathlib import Path
from urllib.request import urlopen

EXPECTED = {'/home/lava/klipper/klippy/extras/gcode_move.py': '1de8e2545d783ffaab34c753424f535dda235cfd0108c14335dc1f02c88a2c0c',
 '/home/lava/klipper/klippy/extras/heaters.py': '8220bb56db2fd1d47a00b63eb5a293adb74be5dc4b35727f09a11fb007fd0349',
 '/home/lava/klipper/klippy/extras/print_task_config.py': 'c3f90b20f2bb64fd363ed13df5464920477f87d092f115b80683e304089643f4',
 '/home/lava/klipper/klippy/extras/u1dd_bench.py': '1d32b7808f20ee8cfe06e93458163b52434d08d1ebc16c6de7407ca005490d83',
 '/home/lava/klipper/klippy/extras/u1x12_print_demo.py': '3baa79115d533a12a6988bff3827614c6df775e45667ef16d9a3db5d2da4d0a6',
 '/home/lava/klipper/klippy/extras/virtual_sdcard.py': '38e769f078ee637c3393008e8d0dbb87dc4261ea1f1cd6ae9061fdb23673dc1e',
 '/home/lava/klipper/klippy/gcode.py': 'e857546ab17e0bca13a0286cf8ea50f2271382702412a2df269183f12bc8e484',
 '/home/lava/klipper/klippy/kinematics/extruder.py': 'a297c2094cc26e195db1df5620bf27ef1ca054452beb9cecaddc03b23ceb6393',
 '/home/lava/printer_data/config/fluidd.cfg': '11164a76a1212f3cb542a7d703ce7b362ea1e580154e61079e380fe9bfeb089b',
 '/userdata/u1x8-kiosk-v0.1.0/can_dock_motion.py': '90fe17442cd37b72cfa256354fe5b780540287aa6a549403a4d886354c239a0b',
 '/userdata/u1x8-kiosk-v0.1.0/dock2_swap.py': 'c4578650ed297622cbdfa4ffe8c9e4cd3649a403d4d31eb7cff84de20bc51b0b',
 '/userdata/u1x8-kiosk-v0.1.0/print_dock_worker.py': 'df284b1a65c4c51adc90a5c6be60117d5c07c529e23689a5c274e6bda16c013a'}

def get(path):
    with urlopen("http://127.0.0.1:7125/"+path,timeout=5) as response:
        return json.load(response)["result"]

