"""Shorten the reviewed demo's moves between toolchange retract and park."""

from decimal import Decimal
from hashlib import sha256
from math import dist
import re


SOURCE_HASH = '33e4eae4df88647fc5e9501155a1884a5efd767094ea03cca477fc18640a013a'
HEATER_OFF = re.compile(r'UX_DEMO_HEAT TOOL=(\d+) TEMP=0 WAIT=0')
SPIRAL = re.compile(r'G1 X([\d.]+) Y([\d.]+) Z([\d.]+)')
MOVE = re.compile(r'G[01](?:\s|$)')
AXIS = re.compile(r'([XYZEF])([+-]?(?:\d+(?:\.\d*)?|\.\d+))')
AXES = 'XYZ'


def command(line):
    return line.partition(';')[0].strip()


def is_metadata(line):
    return not line or line.startswith('M73 ')


def motion_states(commands):
    xyz = [None] * 3
    absolute, relative_e = True, False
    feed = None
    states = []
    for cmd in commands:
        states.append((tuple(xyz), absolute, relative_e, feed))
        if cmd in ('G90', 'G91'):
            absolute = cmd == 'G90'
        elif cmd in ('M82', 'M83'):
            relative_e = cmd == 'M83'
        elif MOVE.match(cmd) or cmd.startswith('G92 '):
            for axis, value in AXIS.findall(cmd):
                amount = Decimal(value)
                if axis == 'F':
                    feed = amount
                elif axis in AXES:
                    index = AXES.index(axis)
                    if absolute or cmd.startswith('G92 '):
                        xyz[index] = amount
                    else:
                        xyz[index] += amount
    return states


def shorten(source):
    if sha256(source).hexdigest() != SOURCE_HASH:
        raise ValueError('Expected the reviewed next-tool-preheat demo.')
    lines = source.decode().splitlines()
    commands = [command(line) for line in lines]
    states = motion_states(commands)
    changes, removed, distances = {}, set(), []

    for index, cmd in enumerate(commands):
        if not HEATER_OFF.fullmatch(cmd):
            continue
        outgoing = [c for c in commands[index - 5:index] if not is_metadata(c)]
        if outgoing[-1] != 'G1 E-10 F1800':
            raise ValueError('Expected the existing 10 mm toolchange retract.')
        start = next(i for i in range(index + 1, index + 8) if not is_metadata(commands[i]))
        relative = next(i for i in range(start + 1, start + 35) if commands[i] == 'G91')
        spiral = [(i, SPIRAL.fullmatch(commands[i])) for i in range(start + 1, relative)
                  if not is_metadata(commands[i])]
        lift, restore = [i for i in range(relative + 1, relative + 6)
                         if not is_metadata(commands[i])][:2]
        following = [c for c in commands[restore + 1:restore + 9] if not is_metadata(c)]
        if (commands[start] != 'G1 F30000' or len(spiral) != 23
                or any(match is None for _, match in spiral)
                or (commands[lift], commands[restore]) != ('G1 Z1.5 F1800', 'G90')
                or following[:2] != ['G1 F21000', 'M400']
                or not following[2].startswith('UX_DEMO_TOOL TOOL=')):
            raise ValueError('Unexpected tower departure around line %d.' % (index + 1))

        initial, absolute, relative_e, _ = states[start]
        points = [tuple(Decimal(v) for v in match.groups()) for _, match in spiral]
        x, y, z = points[-1]
        raised = z + Decimal('1.5')
        if (not absolute or not relative_e or None in initial
                or not initial[2] < z or dist(initial[:2], (x, y)) > 1.
                or states[restore][0] != (x, y, raised)):
            raise ValueError('The original tower departure does not have a reviewed endpoint.')

        changes[start] = [f'G1 Z{raised:f} F1800', f'G1 X{x:f} Y{y:f} F30000']
        removed.update(i for i, _ in spiral)
        removed.update((relative, lift, restore))
        original_route = sum(dist(a, b) for a, b in zip([initial, *points], points)) + 1.5
        distances.append(original_route - float(raised - initial[2]) - dist(initial[:2], (x, y)))

    if len(changes) != 70:
        raise ValueError('Expected all 70 physical toolchange departures.')
    output = []
    for index, line in enumerate(lines):
        if index in changes:
            output.extend(changes[index])
        elif index not in removed:
            output.append(line)
    output.insert(3, '; Direct lift from the tower before the existing toolchange.')
    return '\n'.join(output) + '\n', distances


def verify(before, after):
    def checkpoints(text):
        commands = [command(line) for line in text.splitlines()]
        return [
            (cmd, state) for cmd, state in zip(commands, motion_states(commands))
            if cmd.startswith(('UX_DEMO_', 'M104 ', 'M109 ', 'BED_MESH_', 'G92 '))
            or MOVE.match(cmd) and any(axis == 'E' for axis, _ in AXIS.findall(cmd))
        ]

    if checkpoints(before) != checkpoints(after):
        raise ValueError('Toolchange, heat, mesh, or extrusion state changed.')
