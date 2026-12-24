"""Apply the attended print conversion to a reviewed X12 demo export."""

from hashlib import sha256
import re


SELECT = re.compile(r'T(\d+)(?:\s|$)')
EXPLICIT_TOOL = re.compile(r'(?:^|\s)T(\d+)(?=\s|$)')
TEMPERATURE = re.compile(r'(?:^|\s)S([+-]?(?:\d+(?:\.\d*)?|\.\d+))(?=\s|$)')
HEAD_ORDER = (1, 5, 9, 2, 6, 10, 3, 7, 11, 4, 8, 12)
REVIEWED_EXPORTS = {'6bf1453867682d4bc3f0e5bd5b46a58fba8626200d0523369a90bb51357a83bf'}
EXPECTED_TOOLS = tuple(range(1, 13))


def inspect(lines):
    """Check the stock startup, physical tool order and tower settings."""
    settings = {}
    layer = -1
    picks = []
    selected = None
    first_parked_heat = None
    for index, line in enumerate(lines):
        if line.startswith(';LAYER_CHANGE'):
            layer += 1
        if line.startswith('; '):
            key, separator, value = line[2:].partition(' = ')
            if separator:
                settings[key] = value
        command = line.partition(';')[0].strip()
        selector = SELECT.fullmatch(command)
        if selector:
            selected = int(selector[1]) + 1
            picks.append((layer, selected))
        if first_parked_heat is None and command.startswith(('M104 ', 'M109 ')):
            explicit = EXPLICIT_TOOL.search(command)
            target = TEMPERATURE.search(command)
            if explicit and target and float(target[1]) > 0:
                tool = int(explicit[1]) + 1
                if tool >= 5 and tool != selected:
                    first_parked_heat = index

    preflight = [tool for layer, tool in picks if layer == -1]
    first_layer = [tool for layer, tool in picks if layer == 0]
    changes = sum(old != new for (_, old), (_, new) in zip(picks, picks[1:]))
    if (preflight != [1, 1, 1] or (preflight[-1], *first_layer) != HEAD_ORDER
            or set(tool for _, tool in picks) != set(EXPECTED_TOOLS)
            or changes != 70 or picks[-1] != (5, 1) or first_parked_heat is None):
        raise ValueError('Expected the reviewed interleaved X12 demo with a stock T1 start and finish.')

    expected = {
        'filament_map': ','.join(map(str, EXPECTED_TOOLS)),
        'nozzle_diameter': ','.join(['0.4'] * 12),
        'extruder_offset': ','.join(['0x0'] * 12),
        'enable_prime_tower': '1',
        'wipe_tower_type': 'type2',
        'use_relative_e_distances': '1',
    }
    for key, value in expected.items():
        if settings.get(key) != value:
            raise ValueError(f'Unexpected {key} in the demo export.')
    startup = settings['machine_start_gcode'].replace(r'\n', '\n')
    if startup.count('\nPRINT_START\n') != 1 or startup.count(';SIDECAR:REQUEST=1') != 1:
        raise ValueError('The input is missing the reviewed stock startup sequence.')
    return first_parked_heat


def render(data):
    if sha256(data).hexdigest() not in REVIEWED_EXPORTS:
        raise ValueError('Review the new Orca export before converting it.')
    lines = data.decode('utf-8-sig').splitlines()
    boundary = inspect(lines)
    executable = [(index, line.partition(';')[0].strip()) for index, line in enumerate(lines)
                  if line.partition(';')[0].strip()]
    lookahead = {index: [command for _, command in executable[row + 1:row + 3]]
                 for row, (index, _) in enumerate(executable)}
    selected = None
    runtime = False
    tools = ','.join(map(str, EXPECTED_TOOLS))
    output = [f'UX_DEMO_BEGIN INITIAL_TOOL=1 TOOLS={tools} PRIME10=1', '; Attended X12 demo, 0.4 mm PLA']

    for index, line in enumerate(lines):
        command = line.partition(';')[0].strip()
        if line.strip() == ';SIDECAR:REQUEST=1':
            continue
        if index == boundary:
            if selected != 1:
                raise ValueError('Stock startup did not leave T1 selected.')
            output.append('UX_DEMO_READY')
            runtime = True
        if command == 'PRINT_END X12_PRIME10=1 X12_RETRACTED=1.5' and runtime:
            if selected != 1:
                raise ValueError('The attended demo must finish on T1.')
            output.append('UX_DEMO_FINISH')
            runtime = False
        selector = SELECT.fullmatch(command)
        if selector:
            selected = int(selector[1]) + 1
            if runtime:
                output.append(f'UX_DEMO_TOOL TOOL={selected}')
                continue
        if runtime and command.startswith('SM_PRINT_PREEXTRUDE_FILAMENT '):
            continue
        if runtime and command.split(' ', 1)[0] in ('M104', 'M109'):
            explicit, target = EXPLICIT_TOOL.search(command), TEMPERATURE.search(command)
            tool = int(explicit[1]) + 1 if explicit else selected
            if tool not in EXPECTED_TOOLS or target is None:
                raise ValueError(f'Unknown temperature request at line {index + 1}.')
            temperature = float(target[1])
            wait = command.startswith('M109')
            if wait and tool != selected:
                if not any(SELECT.fullmatch(candidate) and int(candidate[1:]) + 1 == tool
                           for candidate in lookahead[index]):
                    raise ValueError(f'Unexpected parked-tool heat wait at line {index + 1}.')
                continue
            if temperature == 70:
                temperature = 0
            output.append(f'UX_DEMO_HEAT TOOL={tool} TEMP={temperature:g} WAIT={int(wait)}')
            continue
        output.append(line)
    if runtime or output.count('UX_DEMO_FINISH') != 1:
        raise ValueError('Expected one completed attended print section.')
    return '\n'.join(output) + '\n'
