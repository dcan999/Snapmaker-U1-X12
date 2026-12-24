"""Schedule one parked preheat per physical swap in the reviewed demo."""

from collections import Counter
from hashlib import sha256
from math import dist
import re


REVIEWED_DEMO = '7093035bf4dcd0f658261bcd1068e274e62262e81b10e25e32682970e663f9b8'
PICK = re.compile(r'UX_DEMO_TOOL TOOL=(\d+)')
HEAT = re.compile(r'UX_DEMO_HEAT TOOL=(\d+) TEMP=(\d+) WAIT=(\d+)')
MOVE = re.compile(r'G[01](?:\s|$)')
AXIS = re.compile(r'([XYZEF])([+-]?(?:\d+(?:\.\d*)?|\.\d+))')
LEAD_SECONDS = 15.


def move_times(commands):
    """Estimate elapsed programmed motion, excluding dock and heater waits."""
    xyz = [0., 0., 0.]
    absolute = True
    feed = elapsed = 0.
    times = []
    for command in commands:
        times.append(elapsed)
        if command in ('G90', 'G91'):
            absolute = command == 'G90'
        if not MOVE.match(command):
            continue
        axes = {name: float(value) for name, value in AXIS.findall(command)}
        last = xyz[:]
        for i, name in enumerate('XYZ'):
            if name in axes:
                xyz[i] = axes[name] if absolute else xyz[i] + axes[name]
        feed = axes.get('F', feed)
        if feed > 0.:
            length = dist(last, xyz) or abs(axes.get('E', 0.))
            elapsed += 60. * length / feed
    return times


def exchanges(commands, ready, finish):
    active = 1
    start = ready + 1
    for index in range(start, finish):
        match = PICK.fullmatch(commands[index])
        if match and int(match[1]) != active:
            incoming = int(match[1])
            yield start, index, active, incoming
            active, start = incoming, index + 1
    yield start, finish, active, None


def render(source):
    if sha256(source).hexdigest() != REVIEWED_DEMO:
        raise ValueError('Expected the reviewed 15 mm³ demo export.')
    lines = source.decode().splitlines()
    commands = [line.partition(';')[0].strip() for line in lines]
    ready = commands.index('UX_DEMO_READY')
    finish = commands.index('UX_DEMO_FINISH')
    times = move_times(commands)
    added, removed = {}, set()
    planned = []

    for start, end, active, incoming in exchanges(commands, ready, finish):
        temperature_events = [(i, tuple(map(int, match.groups()))) for i in range(start, end)
                              if (match := HEAT.fullmatch(commands[i]))]
        park_heats = [i for i, (tool, temperature, wait) in temperature_events
                      if tool != active and temperature > 0 and not wait]
        removed.update(park_heats)
        if incoming is None:
            continue

        next_select = next((i for i in range(end + 1, finish)
                            if PICK.fullmatch(commands[i])), finish)
        next_waits = [int(match[2]) for i in range(end + 1, next_select)
                      if (match := HEAT.fullmatch(commands[i]))
                      and int(match[1]) == incoming and int(match[3]) == 1]
        if len(next_waits) != 1 or next_waits[0] != 220:
            raise ValueError(f'Expected one verified 220 °C print wait for incoming T{incoming}.')

        if start == ready + 1:
            # Use the reviewed stock startup's first parked T5 heat request.
            warmups = [i for i in park_heats
                       if int(HEAT.fullmatch(commands[i])[1]) == incoming]
            if len(warmups) != 1 or commands[warmups[0]] != 'UX_DEMO_HEAT TOOL=5 TEMP=220 WAIT=0':
                raise ValueError('Unexpected initial T5 preheat.')
            insertion = warmups[0]
        else:
            # A later active AUX heat or an explicit heater-off for the
            # incoming tool would otherwise clear its parked target.
            earliest = 1 + max((i for i, (tool, temperature, _wait) in temperature_events
                                if (tool == active and temperature > 0)
                                or (tool == incoming and temperature == 0)), default=start - 1)
            candidates = [i for i in range(earliest, end) if MOVE.match(commands[i])]
            if not candidates:
                raise ValueError(f'No reviewed motion interval for the T{active} to T{incoming} preheat.')
            insertion = min(candidates, key=lambda i: abs(times[end] - times[i] - LEAD_SECONDS))

        added[insertion] = f'UX_DEMO_HEAT TOOL={incoming} TEMP=220 WAIT=0'
        planned.append((active, incoming, times[end] - times[insertion]))

    if len(planned) != 70:
        raise ValueError('Expected all 70 known exchanges in the demo.')
    output = []
    for i, line in enumerate(lines):
        if i in added:
            output.append(added[i])
        if i not in removed:
            output.append(line)
    output.insert(2, '; X12 preheats the next physical head in the print order')
    return '\n'.join(output) + '\n', planned


def verify(source, revised):
    """Replay the print worker's parked-target restrictions without hardware."""
    def commands(text):
        return [line.partition(';')[0].strip() for line in text.splitlines()]

    before, after = commands(source), commands(revised)
    heat_without_wait = re.compile(r'UX_DEMO_HEAT TOOL=\d+ TEMP=220 WAIT=0')
    assert [c for c in before if c and not heat_without_wait.fullmatch(c)] == [
        c for c in after if c and not heat_without_wait.fullmatch(c)]

    ready = after.index('UX_DEMO_READY')
    finish = after.index('UX_DEMO_FINISH')
    active, preheating = 1, None
    powered = set()
    preheated = Counter()
    for c in after[ready + 1:finish]:
        if (pick := PICK.fullmatch(c)) and int(pick[1]) != active:
            incoming = int(pick[1])
            assert incoming in powered, f'T{incoming} arrived without a preheat target'
            preheated[incoming] += 1
            powered.discard(active)
            active = incoming
            if preheating == active:
                preheating = None
        elif (setting := HEAT.fullmatch(c)):
            tool, temperature, wait = map(int, setting.groups())
            if temperature == 0:
                powered.discard(tool)
                if preheating == tool:
                    preheating = None
            else:
                if tool != active:
                    assert not wait
                    assert not (powered - {active, tool}), 'Multiple parked heater targets'
                    preheating = tool
                if tool >= 5:
                    powered.difference_update({t for t in powered if t >= 5 and t not in (active, tool)})
                powered.add(tool)
        assert len(powered - {active}) <= 1
    assert sum(preheated.values()) == 70
    return preheated
