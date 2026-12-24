"""Direct RC3 integration and virtual SD routing without a printer."""
import hashlib
import math
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'direct'))
from assemble import integrate
from check import EXPECTED
from x12_direct.sd_bridge import MARKER, REQUEST, requested
from x12_direct.terminal import presentation_z
from x12_direct.router import START, plan


class DirectTests(unittest.TestCase):
    def test_integration(self):
        path = ROOT / 'src/klipper/extras/u1x12_print_demo.py'
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),
                         EXPECTED['/home/lava/klipper/klippy/extras/' + path.name])
        result = integrate(path.read_text())
        self.assertIn('self.link.open(self.direct.endpoint())', result)
        with self.assertRaises(ValueError):
            integrate(result)

    def test_request(self):
        for marker in (MARKER, REQUEST):
            self.assertTrue(requested(marker + b'\nPRINT_START\n'))
        self.assertFalse(requested(b';SIDECAR:REQUEST=1\n'))
        self.assertFalse(requested(b'; settings = ' + REQUEST + b'\n'))
        self.assertFalse(requested(REQUEST))

    def test_invalid_header(self):
        for header in (REQUEST + b'\n' + MARKER, b'PRINT_START\n' + REQUEST,
                       b';X12:REQUEST=0', REQUEST + b'\n' + REQUEST):
            with self.subTest(header=header), self.assertRaises(ValueError):
                requested(header + b'\n')

    def test_route(self):
        startup = '\n'.join(START).replace('TOTAL_LAYER=*', 'TOTAL_LAYER=1')
        job = startup + '''
G1 E10 F1800
G1 E-10 F1800
M109 T8 S220
M400
T8
M109 T8 S220
G1 E10 F1800
PRINT_END X12_PRIME10=1 X12_RETRACTED=0
TIMELAPSE_STOP
'''
        route, changes = plan(job)
        self.assertEqual(route, [1, 9])
        self.assertIn('UX_DIRECT_END', changes.values())
        for bad in ('M400', 'G1 E-10 F1800', 'TIMELAPSE_STOP'):
            with self.subTest(missing=bad), self.assertRaises(ValueError):
                plan(job.replace('\n' + bad + '\n', '\n'))

    def test_bed_presentation(self):
        for z, limit, expected in ((10, 270, 200), (196, 270, 201),
                                   (269, 270, 270), (271, 275, 271)):
            self.assertEqual(presentation_z(z, limit), expected)
        for z in (math.nan, -1, 271):
            with self.assertRaises(ValueError):
                presentation_z(z, 270)
