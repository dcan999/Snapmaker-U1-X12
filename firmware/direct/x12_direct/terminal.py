"""Attended Prime10 AUX terminal park."""
import math


def presentation_z(z, maximum):
    """Stock presentation policy in machine coordinates. Never move toward the nozzle."""
    if not (math.isfinite(z) and math.isfinite(maximum) and 0 <= z <= maximum):
        raise ValueError('Invalid Z position or limit at print end')
    limit = min(maximum, 270.5)
    target = 200.0 if z < 195 else z + (5.0 if z < 265 else 2.0)
    return max(z, min(target, limit))


def present(d):
    d.check()
    native, pos = d.axes()  # Requires homed XYZ and enabled travel limits.
    target = presentation_z(pos[2], native['axis_maximum'][2])
    if target - pos[2] > .001:
        d.head.manual_move([None, None, target], 2000.0 / 60.0)
        d.head.wait_moves()
        d.check()
        _, end = d.axes()
        if abs(end[2] - target) > .001:
            raise ValueError('Unexpected Z after bed presentation')


def finish_aux(d, gcmd, apply_offset):
    """Place the final AUX head. The caller must use parked-only cleanup on success."""
    d.from_file(gcmd)
    try:
        t = d.active
        if (d.phase != 'printing' or t not in range(5,13) or t not in d.allowed
                or d.stage_two or d.bench_mode or d.cancelling or d.owner.internal
                or d.owner.active_dock is not None or d.owner.lift != 'UP'):
            raise ValueError('Unexpected direct-print terminal state')
        d.head.wait_moves()
        d.check()
        tools, attached = d.stock()
        if attached is not None or d.head.get_extruder() is not d.frames[t][0]:
            raise ValueError('Final head mismatch')
        d.assert_aux(t)
        d.link.call('verify_up', d.check)
        ledger = d.prime
        state = d.gm.get_status()
        native, pos = d.axes()
        if (not ledger.enabled or ledger.current != t or ledger.first or ledger.end_due
                or ledger.blocked or not math.isfinite(ledger.debt)
                or not 0 <= ledger.debt <= 10 or state['absolute_extrude']
                or not state['absolute_coordinates'] or d.gm.extrude_factor != 1.
                or any(abs(state['position'][i]-pos[i]) > 1e-6 for i in (0,1))):
            raise ValueError('Invalid final extrusion or coordinate state')
        clear = max(10., pos[2]+3.)
        if clear > native['axis_maximum'][2] or not d.owner.bed_clear(native, clear):
            raise ValueError('No clearance for final park')
        _, rate = d.travel_rates(tools[(t-1)%4][0])
        remaining = 10.-ledger.debt
        if remaining > 0.001:
            if not d.frames[t][0].get_heater().can_extrude:
                raise ValueError('Final head too cold for retract')
            d.gcode.run_script_from_command('G1 E-%.6f F1800' % remaining)
            d.head.wait_moves()
        d.check()
        ledger.verify(t)
        d.phase = 'exchange'
        d.owner.internal = True
        try:
            d.head.manual_move([None,None,clear],rate)
            d.head.wait_moves()
            native,pos = d.axes()
            if abs(pos[2]-clear)>.001 or not d.owner.bed_clear(native,pos[2]):
                raise ValueError('Park clearance not reached')
            d.transfer(gcmd,t,'PLACE')
            d.head.wait_moves()
            d.assert_aux(None)
            if (d.stock()[1] is not None or d.head.get_extruder() is not d.frames[1][0]
                    or d.owner.active_dock is not None or d.owner.lift != 'UP'):
                raise ValueError('Final parked state unverified')
            d.link.call('verify_up', d.check)
            for tool in d.allowed:
                d.tool_heat_off(tool)
            present(d)
            apply_offset(d.gcode,d.gm,d.frames[1][1])
            d.gm.reset_last_position()
            d.link.call('finish',d.check)
            ledger.parked(t)
            ledger.clear()
            d.phase = 'complete'
            d.shutdown()
            d.owner.finish_manual_session()
            d.owner.reset()
            d.started_marker = False
            d.active = None
            d.phase = 'idle'
        finally:
            d.owner.internal = False
    except Exception as exc:
        d.fault_stop(exc)
        raise gcmd.error(str(exc),action='cancel') from None
