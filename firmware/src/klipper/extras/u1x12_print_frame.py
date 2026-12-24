"""Resolve physical tool offsets in the stock coordinate frame."""

import json
import math


USB_SLOTS = {4: 7, 5: 6, 6: 5, 7: 4, 8: 9, 9: 8, 10: 11, 11: 10}
PHYSICAL_TOOLS = range(1, 13)


def extruder_name(tool):
    return 'extruder' if tool == 1 else f'extruder{tool - 1}'


def xyz(value):
    if (not isinstance(value, (tuple, list)) or len(value) != 3
            or any(type(axis) not in (int, float) or not math.isfinite(axis) for axis in value)):
        raise ValueError('Expected three finite XYZ calibration values.')
    return tuple(value)


def matches(first, second):
    return all(math.isclose(a, b, abs_tol=1e-6, rel_tol=0.) for a, b in zip(first, second))


def saved_tool_offsets(store):
    saved = store['u1x12_calibration']
    records = saved['tools']
    if saved['version'] != '0.1.1' or set(records) != {f'T{tool}' for tool in PHYSICAL_TOOLS}:
        raise ValueError('Complete and verify the twelve-head XYZ calibration first.')
    stock = [xyz(store[extruder_name(tool)]['base_position']) for tool in range(1, 5)]
    origin = tuple((min(axis) + max(axis)) / 2. for axis in tuple(zip(*stock))[:2]) + (stock[0][2],)
    if not matches(origin, xyz(saved['stock_origin_mm'])):
        raise ValueError('The AUX calibration frame differs from the stock calibration.')
    offsets = {}
    for tool in PHYSICAL_TOOLS:
        row = records[f'T{tool}']
        name = extruder_name(tool)
        if (type(row['tool']) is not int or row['tool'] != tool or row['native_extruder'] != name
                or row['coil'] != 'inductance_coil ' + name or row['offset_readback'] is not True):
            raise ValueError(f'T{tool} calibration identity changed.')
        center = xyz(row['raw_center_mm'])
        offset = xyz(row['xyz_offset_mm'])
        if (not matches(offset, tuple(value - reference for value, reference in zip(center, origin)))
                or (tool <= 4 and not matches(center, stock[tool - 1]))):
            raise ValueError(f'T{tool} saved XYZ offset disagrees with its calibration.')
        offsets[tool] = offset
    return offsets


def load_tool_frame(printer, tool, eventtime):
    if type(tool) is not int or tool not in PHYSICAL_TOOLS:
        raise ValueError('Unknown X12 physical tool.')
    name = extruder_name(tool)
    head = printer.lookup_object(name)
    if head.extruder_index != tool - 1:
        raise ValueError(f'T{tool} extruder index disagrees with its physical identity.')
    if tool > 4:
        optional = printer.lookup_object('u1dd_optional').get_status(eventtime)
        mapping = {int(index): slot for index, slot in optional['tool_usb_slots'].items()}
        bench = printer.lookup_object('u1dd_bench')
        if (optional['version'] != 'optional-v1-u1x12-split-hubs1' or mapping != USB_SLOTS
                or tool - 1 not in optional['present_tools'] or bench.tools.get(tool - 1) is not head):
            raise ValueError(f'Check the split-hub mapping and connection for T{tool}.')
    path = printer.lookup_object('extruder_config_bak').base_position_config_path
    with open(path, encoding='utf-8') as stream:
        offset = saved_tool_offsets(json.load(stream))[tool]
    return head, offset


def apply_offset(gcode, gm, offset):
    command = gcode.create_gcode_command('SET_GCODE_OFFSET', '', {
        **{axis: repr(value) for axis, value in zip('XYZ', offset)}, 'MOVE': '0',
    })
    gm.cmd_SET_GCODE_OFFSET(command)
    if not matches(xyz(gm.get_status()['homing_origin'][:3]), offset):
        raise ValueError('The active XYZ offset disagrees with the saved calibration.')


def check_stationary_frame(printer, gcode, carriage, tool):
    """Exercise the selected extruder and offset, then restore the cold bench frame."""
    now = printer.get_reactor().monotonic()
    selected, offset = load_tool_frame(printer, tool, now)
    gm = printer.lookup_object('gcode_move')
    old_head = carriage.get_extruder()
    old_position = tuple(carriage.get_position())
    old_base = list(gm.base_position)
    old_origin = list(gm.homing_position)
    old_factor = gm.extrude_factor
    carriage.flush_step_generation()
    try:
        carriage.set_extruder(selected, selected.last_position)
        gm._handle_activate_extruder()
        apply_offset(gcode, gm, offset)
        if carriage.get_extruder() is not selected or tuple(carriage.get_position()[:3]) != old_position[:3]:
            raise ValueError('The offset readback did not preserve stationary XYZ and the mapped head.')
        result = {'verified': True, 'tool': tool, 'extruder': selected.get_name(),
                  'usb_slot': USB_SLOTS[tool - 1], 'applied_xyz_mm': list(offset)}
    finally:
        carriage.set_extruder(old_head, old_position[3])
        gm.reset_last_position()
        gm.base_position[:] = old_base
        gm.homing_position[:] = old_origin
        gm.extrude_factor = old_factor
    return result
