"""Machine-coordinate legs for the supervised toolchange test."""

import json
import math
import os
import re

from .u1x8_adock_preview import make_path


OBJECT = 'u1x12_dock2_test'
# The U1 parser ends the command name at a digit followed by another letter.
COMMAND = 'UX_DOCK_TWO_LIVE_TEST'
HOME_XY = 'UX_UI_HOME_XY_ONLY'
REVISION = 9
PERCENTS = (10, 25, 50, 75, 100)
STOCK_NAMES = ('extruder', 'extruder1', 'extruder2', 'extruder3')
CROSS_FRONT_Y = 1.0
DOCK_BED_Z = 7.0
CROSS_LIFTS = {
    2: {'LOWER': {2: 'DOWN'}, 'TRANSFER': {2: 'UP', 3: 'DOWN'}, 'RAISE': {3: 'UP'}},
    3: {'LOWER': {2: 'DOWN', 3: 'DOWN'}, 'TRANSFER': {3: 'UP'}, 'RAISE': {2: 'UP'}},
}


def tool_dock(tool):
    return 1 if tool <= len(STOCK_NAMES) else 2 + (tool - 5) // 4


WIPE_MARGIN_Y = 6.0
WIPE_CUTOFF_SPEED = 5000.0 / 60.0
WIPE_TRAVEL_SPEED = 10000.0 / 60.0
WIPE_BRUSH_SPEED = 5000.0 / 60.0
WIPE_BRUSH_ACCEL = 5000.0
WIPE_BED_Z = 7.0
WIPE_MAX_ACCEL = 10000.0


def cold_wipe_paths(seat_x, seat_y, clear_y, direction, pickup_x):
    # Stock macro coordinates are relative to the parked nozzle position.
    cutoff_y = seat_y - 32.7 + 21.5
    brush_shift_y = 8.5
    brush_shift_x = 0.5
    brush_entry_y = seat_y - 21.7 + brush_shift_y
    rear_limit = seat_y - WIPE_MARGIN_Y
    if not (clear_y < brush_entry_y < cutoff_y <= rear_limit):
        raise ValueError('Safe Y must be forward of both cleaning features.')

    cutoff_outer_x = seat_x + direction * 10.0
    cutoff_inner_x = seat_x + direction * .5
    cutoff_x = [cutoff_outer_x]
    for _ in range(3):
        cutoff_x.extend((cutoff_inner_x, cutoff_outer_x))
    cutoff_x.append(pickup_x)

    # Shorten the rearward strokes at the seat margin. Preserve the four
    # progressively offset lanes and the stock withdrawal through the brush.
    stock_brush = (
        (10., -21.7), (9., -6.7), (9., -21.7), (8., -6.7),
        (8., -21.7), (7., -6.7), (7., -21.7), (6., -6.7),
        (5., -14.7), (10., -21.7),
    )
    brush_moves = [
        (seat_x + direction * (x + brush_shift_x),
         min(seat_y + y + brush_shift_y, rear_limit), WIPE_BRUSH_SPEED)
        for x, y in stock_brush
    ]
    brush_moves.extend(((pickup_x, brush_entry_y, WIPE_BRUSH_SPEED),
                        (pickup_x, clear_y, WIPE_TRAVEL_SPEED)))

    return {
        'CUTOFF_APPROACH': ((pickup_x, clear_y), [(pickup_x, cutoff_y, WIPE_CUTOFF_SPEED)]),
        'CUTOFF': ((pickup_x, cutoff_y), [(x, cutoff_y, WIPE_CUTOFF_SPEED) for x in cutoff_x]),
        'BRUSH_APPROACH': ((pickup_x, cutoff_y), [(pickup_x, brush_entry_y, WIPE_TRAVEL_SPEED)]),
        'BRUSH': ((pickup_x, brush_entry_y), brush_moves),
    }


# Firmware-side thermal lease and stock calibration steps.
CAL_VERSION = '0.1.1'
CAL_FRONT = (135., 5.)
CAL_COOL_POSITION = (5., 140.)
CAL_MIN_Z = 7.
CAL_PRESENT_Z = 150.
CAL_BED_TEMP = 55.
CAL_PREHEAT_TEMP = 140.
CAL_PROBE_TEMP = 130.
CAL_NOZZLE_TOLERANCE = 5.
CAL_BED_TOLERANCE = 1.5
CAL_LEASE_S = 4.
CAL_TEMP_WAIT_S = 180.
CAL_AUX_TEMPS = (180, 190, 200, 210, 220, 230, 240)
CAL_MANUAL_ACTIONS = (192, 193, 194, 195)
CAL_STOCK = (1, 2, 3, 4)


class FactoryCalibration:
    def __init__(self, owner, mode, aux_temp, tools):
        self.owner = owner
        self.printer = owner.printer
        self.reactor = owner.reactor
        self.gcode = owner.gcode
        self.toolhead = self.printer.lookup_object('toolhead')
        self.oem = self.printer.lookup_object('extruder_offset_calibration')
        self.heaters = self.printer.lookup_object('heaters')
        self.aux_temp = aux_temp
        self.tools = tuple(tools)
        self.mode = mode
        self.factory_scope = False
        self.window = None
        self.failure = None
        self.deadline = 0.
        self.step_ends = 0.
        self.timer = None
        self.stock_targets = {calibration_name(tool): {CAL_PREHEAT_TEMP} for tool in CAL_STOCK}
        self.aux_tool = None
        self.aux_target = 0.
        self.bed_target = CAL_BED_TEMP
        self.saved_oem_results = None
        self.phase = 'start'
        self.heating_health = {}
        idle = self.printer.lookup_object('idle_timeout')
        self.original_idle_timeout = idle.idle_timeout

    def command(self, suffix, **params):
        command = 'EXTRUDER_OFFSET_ACTION_' + suffix
        return self.gcode.create_gcode_command(command, command, {key: str(value) for key, value in params.items()})

    def factory_call(self, handler, command, *, timeout=CAL_TEMP_WAIT_S):
        self.check_lease()
        if self.owner.lift != 'UP' or self.owner.active_dock is not None:
            raise self.printer.command_error('Stock calibration actions require both AUX racks UP.')
        old_internal = self.owner.internal
        self.owner.internal = True
        self.factory_scope = True
        self.step_ends = self.reactor.monotonic() + timeout
        try:
            handler(command)
            self.toolhead.wait_moves()
            self.check_lease()
        finally:
            self.step_ends = 0.
            self.factory_scope = False
            self.owner.internal = old_internal

    def allows_motion(self):
        if not self.factory_scope:
            return False
        self.check_lease()
        if (not self.owner.internal or self.owner.lift != 'UP' or self.owner.active_dock is not None):
            raise self.printer.command_error('AUX racks must be UP during stock calibration motion.')
        return True

    def extend_lease(self):
        if self.failure is None:
            self.deadline = self.reactor.monotonic() + CAL_LEASE_S

    def check_lease(self):
        if self.failure is not None:
            raise self.printer.command_error(self.failure)
        if self.reactor.monotonic() >= self.deadline:
            self.fail('Touchscreen calibration heartbeat expired.')
            raise self.printer.command_error(self.failure)

    def targets(self, eventtime):
        targets = {}
        for key in self.heaters.get_all_heaters():
            short = key.split()[-1]
            targets[short] = self.heaters.lookup_heater(short).get_status(eventtime)
        return targets

    def verify_targets(self, eventtime):
        targets = self.targets(eventtime)
        for name, status in targets.items():
            target = status['target']
            if not math.isfinite(target) or target < 0.:
                raise self.printer.command_error('Invalid calibration heater target.')
            if target == 0.:
                continue
            if name == 'heater_bed' and target == self.bed_target:
                continue
            if target in self.stock_targets.get(name, ()):
                continue
            if self.aux_tool is not None and name == calibration_name(self.aux_tool) and target == self.aux_target:
                continue
            raise self.printer.command_error(f'Unexpected heater target during calibration for {name}.')
        if self.aux_tool is not None and self.aux_target > 0.:
            temp = targets[calibration_name(self.aux_tool)]
            if temp['target'] > 0.:
                self.validate_aux_sensor(self.aux_tool, eventtime)
                if not math.isfinite(temp['temperature']):
                    raise self.printer.command_error(f'T{self.aux_tool} thermistor returned an invalid temperature.')
                if temp['temperature'] > self.aux_target + 20. and self.phase != 'cooling':
                    raise self.printer.command_error(f'T{self.aux_tool} exceeded its calibration heating target.')

    def expected_main_state(self):
        return 2

    def watchdog(self, eventtime):
        if self.failure is not None or self.owner.calibration is not self:
            return self.reactor.NEVER
        try:
            self.check_lease()
            if self.step_ends and eventtime >= self.step_ends:
                self.fail('Calibration heating or factory movement exceeded its time limit.')
                return self.reactor.NEVER
            msm = self.printer.lookup_object('machine_state_manager').get_status(eventtime)
            if (self.phase not in ('start', 'finishing')
                    and int(msm['main_state']) != self.expected_main_state()):
                self.fail('The printer left the supervised calibration or filament service state.')
                return self.reactor.NEVER
            self.verify_targets(eventtime)
        except Exception as exc:
            self.fail(str(exc))
            return self.reactor.NEVER
        return eventtime + .25

    def fail(self, reason):
        if self.failure is not None:
            return
        self.failure = str(reason)
        try:
            self.turn_off()
        except Exception:
            self.printer.invoke_async_shutdown('Calibration heater shutdown could not be verified.')

    def turn_off(self):
        self.heaters.turn_off_all_heaters()
        if self.aux_tool is not None:
            self.aux_off(self.aux_tool)

    def verify_initial(self):
        if self.oem.factory_mode:
            raise self.printer.command_error('Use the stock procedure for factory-mode calibration.')
        if any(state['target'] != 0. for state in self.targets(self.reactor.monotonic()).values()):
            raise self.printer.command_error('Turn off all heater targets before calibration starts.')
        if any(not callable(getattr(self.oem, 'cmd_EXTRUDER_OFFSET_ACTION_' + action, None))
               for action in ('PRESTART', 'HEAT', 'AUTO_CLEAN', 'MANUAL_CLEAN', 'WAIT_COOL',
                              'DETECT_PLATE', 'PROBE_CALIBRATE', 'EXIT')):
            raise self.printer.command_error('The stock XYZ calibration actions are unavailable.')
        # Validate the stock material temperatures before the factory preheat changes anything.
        for tool in sorted(set(self.tools) & set(CAL_STOCK)):
            self.stock_heat_target(tool)
        bench = self.printer.lookup_object('u1dd_bench')
        for tool in self.tools:
            if tool in CAL_STOCK:
                continue
            head = bench.tools.get(tool - 1)
            if head is not self.printer.lookup_object(calibration_name(tool), None) or head is None:
                raise self.printer.command_error(f'T{tool} is missing from the verified AUX heater map.')
            heater = head.get_heater()
            if not heater.min_temp < self.aux_temp <= min(heater.max_temp, bench.heat_limit):
                raise self.printer.command_error(f'T{tool} cannot use the selected AUX clean temperature.')
            self.aux_fan(tool)
            self.printer.lookup_object(f'fan_generic u1dd_t{tool - 1}_part_fan')
        if self.mode == 'ALL':
            store = self.printer.lookup_object('extruder_config_bak', None)
            if (store is None or not callable(getattr(store, '_save_config_atomically', None))
                    or not os.path.isfile(store.base_position_config_path)):
                raise self.printer.command_error('The stock nozzle-position store is unavailable.')

    def begin(self):
        self.saved_oem_results = self.oem.last_xyz_result
        self.oem.last_xyz_result = {calibration_name(tool): None for tool in range(1, 13)}
        self.extend_lease()
        self.timer = self.reactor.register_timer(self.watchdog, self.reactor.monotonic() + .20)
        self.factory_call(self.oem.cmd_EXTRUDER_OFFSET_ACTION_PRESTART, self.command('PRESTART'))
        self.phase = 'cleaning'

    def stock_heat_target(self, tool):
        head = self.printer.lookup_object(calibration_name(tool))
        target = self.oem._get_filament_temp(tool - 1)
        heater = head.get_heater()
        if (type(target) not in (int, float) or not math.isfinite(target)
                or not max(heater.min_temp, heater.min_extrude_temp) <= target <= heater.max_temp
                or target <= CAL_PROBE_TEMP):
            raise self.printer.command_error(f'Review stock T{tool} material and nozzle temperature.')
        return target

    def stock_action(self, operation, tool):
        name = calibration_name(tool)
        params = {'TOOL_ID': f'T{tool - 1}'}
        target = None
        if operation == 'HEAT':
            target = self.stock_heat_target(tool)
            params['HEAT_TEMP'] = target
        elif operation == 'WAIT_COOL':
            target = CAL_PROBE_TEMP
            params['TEMP'] = target
        if target is not None:
            self.stock_targets[name].add(target)
        handler = getattr(self.oem, 'cmd_EXTRUDER_OFFSET_ACTION_' + operation)
        self.factory_call(handler, self.command(operation, **params))
        if target is not None:
            self.stock_targets[name] = {target}
            self.wait_for_temperature(name, target, CAL_NOZZLE_TOLERANCE)
        self.verify_targets(self.reactor.monotonic())

    def aux_fan(self, tool):
        fan = self.printer.lookup_object(f'heater_fan u1dd_t{tool - 1}_nozzle_fan', None)
        if fan is None:
            raise self.printer.command_error(f'T{tool} has no verified heatsink fan.')
        return fan

    def heater_for(self, tool):
        return self.printer.lookup_object(calibration_name(tool)).get_heater()

    def aux_sensor_fresh(self, tool, now):
        heater = self.heater_for(tool)
        mcu = heater.sensor.mcu_adc.get_mcu()
        age = mcu.estimated_print_time(now) - heater.last_temp_time
        return heater.last_temp_time > 0. and math.isfinite(age) and -1. <= age <= 2.

    def aux_fan_running(self, tool, now):
        rpm = self.aux_fan(tool).get_status(now).get('rpm')
        return type(rpm) in (int, float) and math.isfinite(rpm) and rpm > 0.

    def validate_aux_sensor(self, tool, now):
        if not self.aux_sensor_fresh(tool, now):
            raise self.printer.command_error(f'T{tool} thermistor readings are stale.')
        if not self.aux_fan_running(tool, now):
            raise self.printer.command_error(f'T{tool} lost heatsink fan tachometer feedback.')

    def aux_heat(self, tool, mode):
        if self.owner.lift != 'UP' or self.owner.active_dock is not None or self.owner.test_aux_tool != tool:
            raise self.printer.command_error(f'Confirm T{tool} is on the carriage with both racks UP.')
        if mode == 'COOL':
            if self.aux_tool != tool or self.aux_target != self.aux_temp:
                raise self.printer.command_error(f'T{tool} must finish the hot clean before cooling.')
            self.cool_aux(tool)
            return
        if self.aux_tool is not None:
            raise self.printer.command_error('Finish the current AUX nozzle before starting another.')
        target = self.aux_temp if mode == 'HOT' else CAL_PROBE_TEMP
        self.check_lease()
        bench = self.printer.lookup_object('u1dd_bench')
        heater = self.heater_for(tool)
        self.aux_tool, self.aux_target = tool, target
        try:
            if not self.aux_sensor_fresh(tool, self.reactor.monotonic()):
                raise self.printer.command_error(f'T{tool} thermistor readings are stale.')
            bench._fan_test(tool - 1, True)
            end = self.reactor.monotonic() + 8.
            while not self.aux_fan_running(tool, self.reactor.monotonic()):
                self.wait_tick(end, f'T{tool} heatsink fan did not report RPM.')
            arm = self.gcode.create_gcode_command('DD_BENCH_ARM', '', {
                'TOOL': str(tool - 1), 'LIMIT': str(target),
            })
            bench.cmd_ARM(arm)
            self.heaters.set_temperature(heater, target, wait=False)
            self.wait_for_temperature(calibration_name(tool), target, CAL_NOZZLE_TOLERANCE)
        except Exception:
            self.aux_off(tool)
            raise

    def aux_off(self, tool):
        if self.aux_tool != tool:
            return
        bench = self.printer.lookup_object('u1dd_bench')
        disarm = self.gcode.create_gcode_command('DD_BENCH_DISARM', '', {'TOOL': str(tool - 1)})
        bench.cmd_DISARM(disarm)
        self.aux_tool = None
        self.aux_target = 0.

    def move_front(self, x, y, z):
        if not self.allows_motion():
            raise self.printer.command_error('A guarded calibration motion window is required.')
        # Bed clearance precedes XY travel. Leave rear approaches along their own X.
        self.toolhead.manual_move([None, None, z], 15.)
        self.toolhead.wait_moves()
        current = self.toolhead.get_position()
        clear_y = min(current[1], y, 198.)
        self.toolhead.manual_move([None, clear_y], 120.)
        self.toolhead.manual_move([x, None], 120.)
        self.toolhead.manual_move([None, y], 120.)
        self.toolhead.wait_moves()

    def present_aux(self):
        self.factory_call(lambda unused: self.move_front(*CAL_FRONT, CAL_PRESENT_Z),
                          self.command('MANUAL_CLEAN'), timeout=50.)

    def cool_aux(self, tool):
        part = self.printer.lookup_object(f'fan_generic u1dd_t{tool - 1}_part_fan').fan
        cavity = self.printer.lookup_object('fan_generic cavity_fan').fan
        now = self.reactor.monotonic()
        previous_phase = self.phase
        previous_fans = [(fan, fan.get_status(now)['speed']) for fan in (part, cavity)]
        self.phase = 'cooling'
        try:
            self.factory_call(lambda unused: self.move_front(*CAL_COOL_POSITION, CAL_PRESENT_Z),
                              self.command('WAIT_COOL'), timeout=50.)
            self.aux_target = CAL_PROBE_TEMP
            self.heaters.set_temperature(self.heater_for(tool), CAL_PROBE_TEMP, wait=False)
            for fan, _ in previous_fans:
                fan.set_speed_from_command(1.)
            self.wait_for_temperature(calibration_name(tool), CAL_PROBE_TEMP, CAL_NOZZLE_TOLERANCE)
        finally:
            try:
                for fan, speed in previous_fans:
                    fan.set_speed_from_command(speed)
            finally:
                self.aux_off(tool)
                self.phase = previous_phase

    def wait_for_motion_queue(self, action):
        # Heater and probe cleanup can prime print_time after the last move wait.
        # Apply the same queue condition as the next native motion command.
        self.check_lease()
        stop = self.reactor.monotonic() + 3.
        self.toolhead.flush_step_generation()
        message = f'Klipper motion queue did not settle after {action}.'
        while True:
            self.check_lease()
            print_time, estimated, empty = self.toolhead.check_busy(self.reactor.monotonic())
            if (empty and math.isfinite(print_time) and math.isfinite(estimated)
                    and print_time <= estimated):
                break
            self.wait_tick(stop, message)

    def wait_tick(self, stop, message):
        self.check_lease()
        now = self.reactor.monotonic()
        if now >= stop:
            raise self.printer.command_error(message)
        self.reactor.pause(min(stop, now + .20))

    def wait_for_temperature(self, name, target, tolerance):
        heater = self.heaters.lookup_heater(name)
        stop = self.reactor.monotonic() + CAL_TEMP_WAIT_S
        while True:
            self.check_lease()
            now = self.reactor.monotonic()
            measured = heater.get_status(now)
            self.heating_health = {'heater': name, 'target_c': target, 'temperature_c': measured['temperature']}
            if (measured['target'] == target and math.isfinite(measured['temperature'])
                    and abs(measured['temperature'] - target) <= tolerance):
                self.heating_health = {}
                return
            self.wait_tick(stop, f'{name} did not settle to {target:g} °C.')

    def verify_probe_temperature(self, tool):
        self.wait_for_temperature('heater_bed', CAL_BED_TEMP, CAL_BED_TOLERANCE)
        self.wait_for_temperature(calibration_name(tool), CAL_PROBE_TEMP, CAL_NOZZLE_TOLERANCE)

    def heat_is_ready(self, tool):
        status = self.heater_for(tool).get_status(self.reactor.monotonic())
        target = self.stock_heat_target(tool) if tool in CAL_STOCK else self.aux_temp
        if (status['target'] != target or not math.isfinite(status['temperature'])
                or abs(status['temperature'] - target) > CAL_NOZZLE_TOLERANCE):
            raise self.printer.command_error(f'T{tool} is outside the hot cleaning temperature band.')

    def stop_and_exit(self):
        self.turn_off()
        self.phase = 'finishing'
        if self.timer is not None:
            self.reactor.unregister_timer(self.timer)
            self.timer = None
        try:
            state = self.printer.lookup_object('machine_state_manager').get_status()
            if int(state['main_state']) == 2:
                # Restore OEM state and idle timeout with a motion-free exit.
                self.oem.cmd_EXTRUDER_OFFSET_ACTION_EXIT(self.command('EXIT', MOVE=0))
            idle = self.printer.lookup_object('idle_timeout')
            if idle.idle_timeout != self.original_idle_timeout:
                self.gcode.run_script_from_command(f'SET_IDLE_TIMEOUT TIMEOUT={self.original_idle_timeout:g}')
        finally:
            if self.saved_oem_results is not None:
                self.oem.last_xyz_result = self.saved_oem_results
                self.saved_oem_results = None

    def save_full(self, raw_centers, records):
        if self.mode != 'ALL' or set(raw_centers) != set(range(1, 13)):
            raise self.printer.command_error('All twelve measurements are required before saving offsets.')
        self.check_lease()
        # Keep the OEM frame convention: midpoint across the four physical stock
        # heads in XY and stock T1 in Z. Bench AUX metadata is in a separate JSON key.
        axes = list(zip(*(raw_centers[tool] for tool in CAL_STOCK)))
        origin = [(min(axis) + max(axis)) / 2. for axis in axes[:2]] + [raw_centers[1][2]]
        stock = [(self.printer.lookup_object(calibration_name(tool)), raw_centers[tool]) for tool in CAL_STOCK]
        report = {
            'version': CAL_VERSION, 'stock_origin_mm': origin,
            'tools': {f'T{tool}': dict(records[tool],
                                       xyz_offset_mm=[value - reference for value, reference in
                                                      zip(raw_centers[tool], origin)])
                      for tool in range(1, 13)},
        }
        store = self.printer.lookup_object('extruder_config_bak')
        path = store.base_position_config_path
        with open(path, encoding='utf-8') as stream:
            previous = json.load(stream)
        if not isinstance(previous, dict):
            raise self.printer.command_error('The stock extruder-position file has an unexpected format.')
        updated = dict(previous)
        for head, center in stock:
            updated[head.get_name()] = {**previous.get(head.get_name(), {}), 'base_position': center}
        updated['u1x12_calibration'] = report
        store._save_config_atomically(path, updated)
        with open(path, encoding='utf-8') as stream:
            if json.load(stream) != updated:
                raise self.printer.command_error('The twelve-head calibration file failed readback.')
        for head, center in stock:
            head.base_position = center
        self.printer.send_event('probe_inductance_coil: update_extruder_offset')
        # Each OEM listener recalculates offsets. Bind the active stock frame last.
        head = self.toolhead.get_extruder()
        head.active_gcode_offset()
        return report


# Shared stock calibration fixture, expressed in machine coordinates.
CAL_INSERT = (13., 233.5)
CAL_PLATE_CHECK = (13., 220.)
# OEM XYZ_OFFSET_CALIBRATE recipe. Keep the factory sampling and trigger settings.
CAL_PARAMS = dict(item.split('=', 1) for item in (
    'Z_PROBE_Y_MOVE_OFFSET=-1 SAMPLE_RETRACT_DIST=1 SAMPLES_AXIS=1 SAMPLE_DIR=1 '
    'PROBE_FAST_SPEED=2 PROBE_SPEED=2 SAMPLE_DIST=20 SAMPLES_TOLERANCE=0.02 '
    'SAMPLES_TOLERANCE_RETRIES=10 SAMPLES=3 HORIZONTAL_MOVE_X=13 HORIZONTAL_MOVE_Y=234.5 '
    'HORIZONTAL_MOVE_Z=2 RETRACT_Z_HIGHT=0.7 SAMPLE_TRIG_FREQ=450 PROBE_XYZ_MODE=1 '
    'HORIZONTAL_DIST=5 PROBE_POINTS=10 WAIT_BEFORE_SETUP=0.1 WAIT_AFTER_SETUP=0.05 '
    'SAVE_INFO=0 UPDATE_CONFIG=0 SAFETY_CHECK=1'
).split())


def calibration_name(tool):
    return 'extruder' if tool == 1 else f'extruder{tool - 1}'


def xyz_vector(values):
    return (isinstance(values, (tuple, list)) and len(values) == 3
            and all(type(value) in (float, int) and math.isfinite(value) for value in values))


class OffsetCalibration(FactoryCalibration):
    def __init__(self, owner, mode, aux_temp, tools):
        super().__init__(owner, mode, aux_temp, tools)
        self.probe = self.printer.lookup_object('probe')
        self.plate_check = False
        self.reference = None
        ref_offset = self.printer.lookup_object('extruder').gcode_offset
        self.anchor = list(ref_offset) if xyz_vector(ref_offset) else None
        self.result = None
        self.raw_centers = {}
        self.records = {}
        self.saved_result = None
        self.sequence = 0

    def coil(self, tool):
        name = calibration_name(tool)
        key = f'inductance_coil {name}'
        coil = self.printer.lookup_object(key, None)
        expected_mcu = 'mcu e%d' % (tool - 1) if tool <= 4 else 'mcu aux%d' % (tool - 5)
        if (coil is None or coil.name != key or coil.sensor._name != name
                or coil.get_mcu() is not self.printer.lookup_object(expected_mcu, None)):
            raise self.printer.command_error(f'T{tool} has no verified {key} on {expected_mcu}.')
        return coil

    def preflight(self):
        self.verify_initial()
        for tool in self.tools:
            self.coil(tool)
        if self.probe.probe_session.multi_probe_pending:
            raise self.printer.command_error('Finish the running probe operation first.')
        plate = self.printer.lookup_object('gcode_macro _DETECT_PLATE', None)
        if plate is None or any(plate.variables.get(key) != value for key, value in dict(
                hole_x=13, hole_y=233, hole_z=3, solid_x=13, solid_y=220, solid_z=3).items()):
            raise self.printer.command_error('The stock _DETECT_PLATE fixture coordinates differ.')

    def clear(self, gcmd, native, tool, attached):
        stock = tool <= 4
        if (self.owner.lift != 'UP' or self.owner.active_dock is not None
                or attached != (tool - 1 if stock else None)
                or self.owner.test_aux_tool != (None if stock else tool)
                or not self.owner.bed_clear(native, self.toolhead.get_position()[2], minimum_z=CAL_MIN_Z)):
            raise gcmd.error(f'T{tool} must be attached at the guarded bed height with both docks UP.')

    def owns_probe(self, extruder, coil):
        window = self.window
        return (window is not None and self.owner.internal and self.owner.lift == 'UP'
                and self.owner.active_dock is None and self.owner.token is not None
                and window['extruder'] is extruder and window['coil'] is coil
                and self.toolhead.get_extruder() is extruder and self.probe.mcu_probe is coil
                and self.owner.test_aux_tool == window['tool'])

    def owns_aux_probe(self, extruder, coil):
        return self.owns_probe(extruder, coil) and self.window['tool'] is not None

    def validate_position(self, position, *, e=None):
        window = self.window
        self.check_lease()
        if (window is None or not self.owns_probe(window['extruder'], window['coil'])
                or len(position) < 3 or not all(math.isfinite(v) for v in position[:3])
                or not (2. <= position[0] <= 35. and 195. <= position[1] <= 273.)
                or not window['z_min'] - .05 <= position[2] <= window['z_max']
                or (e is not None and abs(e - window['e']) > 1e-8)):
            raise self.printer.command_error('Offset calibration motion exceeded its probe window.')

    def scope_move(self, toolhead, newpos):
        if self.window is None or toolhead is not self.toolhead:
            return False
        self.validate_position(newpos, e=newpos[3])
        return True

    def with_probe(self, gcmd, tool, reference_floor, callback):
        self.check_lease()
        head = self.toolhead
        old_head = head.get_extruder()
        old_e = head.get_position()[3]
        old_coil = self.probe.mcu_probe
        selected = self.printer.lookup_object(calibration_name(tool))
        coil = self.coil(tool)
        stock = tool <= 4
        if (stock and (selected is not old_head or selected.binding_probe is not coil
                       or old_coil is not coil)):
            raise gcmd.error(f'The stock T{tool} probe binding disagrees with its attached head.')
        if not stock:
            bench = self.printer.lookup_object('u1dd_bench')
            if bench.tools.get(tool - 1) is not selected or selected.binding_probe is not None:
                raise gcmd.error(f'T{tool} does not match the reviewed AUX bench extruder.')
        ok, freq = coil.sensor.check_coil_freq()
        if ok is not True or not 1200000 <= freq <= 1650000:
            raise gcmd.error(f'T{tool} coil frequency {freq} Hz is outside the 1.20 to 1.65 MHz stock range.')

        # All long XY travel happens at the guarded bed height.
        entry = CAL_PLATE_CHECK if callback == self.detect_plate else CAL_INSERT
        native = head.get_status(self.owner.reactor.monotonic())
        self.owner.verify_path(gcmd, head, native, [(entry[0], entry[1], 120.)])
        head.manual_move(entry, 120.)
        head.wait_moves()
        if self.printer.is_shutdown():
            raise gcmd.error('Klipper stopped before calibration.')
        gm = self.printer.lookup_object('gcode_move')
        accel = head.get_max_velocity()[1]
        old_e_base = gm.base_position[3]
        lower = native['axis_minimum'][2]
        z_min = max(lower, reference_floor) if reference_floor is not None else lower
        z_return = head.get_position()[2]
        helper = self.probe.cmd_helper
        if helper.xyz_offset_probe_status != 'idle' or self.probe.probe_session.multi_probe_pending:
            raise gcmd.error('Another probe operation is active.')
        self.step_ends = self.reactor.monotonic() + 220.
        try:
            if not stock:
                # This activation is local to the metrology window.
                head.flush_step_generation()
                head.set_extruder(selected, old_e)
                selected.binding_probe = coil
                self.probe.set_mcu_probe(coil)
            self.window = {'extruder': selected, 'coil': coil, 'z_min': z_min,
                           'z_max': max(z_return + .05, CAL_PRESENT_Z + 2. if stock else z_return),
                           'e': old_e, 'tool': None if stock else tool}
            result = callback(gcmd)
            # Successful samples must return to the exact Z owned by the dock interlock.
            head.manual_move([None, None, z_return], 10.)
            head.wait_moves()
            if self.printer.is_shutdown() or abs(head.get_position()[2] - z_return) > 1e-6:
                raise gcmd.error('Calibration did not return to the verified bed clearance.')
            return result, freq
        finally:
            # The interlock stays armed until the host finishes the run.
            self.window = None
            self.step_ends = 0.
            try:
                if self.probe.probe_session.multi_probe_pending:
                    self.probe.probe_session.end_probe_session()
            finally:
                head.set_accel(accel)
                if not stock:
                    try:
                        if not self.printer.is_shutdown():
                            head.flush_step_generation()
                    finally:
                        head.set_extruder(old_head, old_e)
                        selected.binding_probe = None
                        self.probe.set_mcu_probe(old_coil)
                        gm.reset_last_position()
                        gm.base_position[3] = old_e_base

    def detect_plate(self, gcmd):
        command = self.command('DETECT_PLATE', PRESENCE=0, CHECK_OK_LIFT_Z=7,
                               CHECK_FAIL_LIFT_Z=int(self.owner.bed_z))
        self.oem.cmd_EXTRUDER_OFFSET_ACTION_DETECT_PLATE(command)
        if self.oem.bed_plate_check is not True:
            raise gcmd.error('The stock calibration plate check did not pass.')
        self.plate_check = True
        self.phase = 'probing'
        return True

    def measure_stock(self, tool):
        name = calibration_name(tool)
        self.oem.last_xyz_result[name] = None
        self.oem.cmd_EXTRUDER_OFFSET_ACTION_PROBE_CALIBRATE(
            self.command('PROBE_CALIBRATE', TOOL_ID=f'T{tool - 1}'))
        return self.oem.last_xyz_result[name]

    def measure(self, gcmd):
        helper = self.probe.cmd_helper
        command = self.owner.gcode.create_gcode_command('PROBE_XYZ_OFFSET_CALIBRATE', '', dict(CAL_PARAMS))
        try:
            with helper.lock:
                helper.xyz_offset_abort = False
                helper.xyz_offset_probe_status = 'probing'
            self.printer.send_event('inductance_coil:probe_start')
            return helper.cmd_PROBE_XYZ_OFFSET_CALIBRATE(command)
        finally:
            with helper.lock:
                helper.xyz_offset_probe_status = 'idle'
                helper.xyz_offset_abort = False
            self.printer.send_event('inductance_coil:probe_end')

    def verify_offset(self, offset):
        gm = self.printer.lookup_object('gcode_move')
        old_base = list(gm.base_position)
        old_origin = list(gm.homing_position)
        before = self.toolhead.get_position()
        command = self.owner.gcode.create_gcode_command('SET_GCODE_OFFSET', '', {
            **{axis: repr(value) for axis, value in zip('XYZ', offset)}, 'MOVE': '0',
        })
        try:
            gm.cmd_SET_GCODE_OFFSET(command)
            if (list(gm.get_status()['homing_origin'][:3]) != offset
                    or self.toolhead.get_position() != before):
                raise self.printer.command_error('Offset readback disagreed with the stationary trial value.')
        finally:
            gm.homing_position[:] = old_origin
            gm.base_position[:] = old_base

    def sample(self, gcmd, tool, native):
        if not self.plate_check or (tool != 1 and self.reference is None):
            raise gcmd.error('Verify the plate is removed and sample T1 before measuring other tools.')
        floor = self.reference[2] - .75 if tool > 4 else None
        self.verify_probe_temperature(tool)

        def measure_checked(command):
            center = self.measure_stock(tool) if tool in CAL_STOCK else self.measure(command)
            if (not xyz_vector(center) or not (9. <= center[0] <= 17. and 229.5 <= center[1] <= 239.5)
                    or not native['axis_minimum'][2] <= center[2] < 2.):
                raise gcmd.error(f'T{tool} returned an invalid calibration center: {center!r}.')
            reference = self.reference if self.reference is not None else center
            delta = [value - origin for value, origin in zip(center, reference)]
            offsets = [value + shift for value, shift in zip(self.anchor, delta)] if self.anchor else delta
            # Exercise firmware offset application and readback with the current
            # nozzle selected. This does not write the stock calibration or move.
            self.verify_offset(offsets)
            return center, delta, offsets

        (center, delta, offsets), freq = self.with_probe(gcmd, tool, floor, measure_checked)
        if self.reference is None:
            self.reference = list(center)
        self.sequence += 1
        self.result = {
            'sample': self.sequence, 'tool': tool, 'native_extruder': calibration_name(tool),
            'coil': f'inductance_coil {calibration_name(tool)}', 'coil_hz': freq,
            'raw_center_mm': center, 'delta_from_t1_mm': delta,
            'stock_frame_offset_mm': offsets if self.anchor is not None else None,
            'offset_readback': True, 'stock_t1_anchor_mm': self.anchor,
        }
        if tool not in self.raw_centers:
            self.raw_centers[tool] = center
            self.records[tool] = dict(self.result)
        if tool not in CAL_STOCK:
            self.oem.last_xyz_result[calibration_name(tool)] = center
        gcmd.respond_info(f'T{tool} center X{center[0]:.4f} Y{center[1]:.4f} Z{center[2]:.4f}.')

    def action(self, action, gcmd, toolhead, native, tools, attached):
        self.check_lease()
        if set('xyz') != set(native['homed_axes']):
            raise gcmd.error('Calibration lost its XYZ position reference.')
        if action == 'CAL_FINISH':
            if attached is not None or self.owner.test_aux_tool is not None or self.owner.lift != 'UP':
                raise gcmd.error('Park the last tool with both AUX racks UP before saving.')
            if self.mode == 'ALL':
                self.saved_result = self.save_full(self.raw_centers, self.records)
            # Factory exit restores position, targets, timeout, and machine state.
            self.phase = 'finishing'
            self.factory_call(self.oem.cmd_EXTRUDER_OFFSET_ACTION_EXIT, self.command('EXIT'), timeout=50.)
            self.stop_and_exit()
            self.owner.bed_z = toolhead.get_position()[2]
            return
        tool = gcmd.get_int('TOOL', minval=1, maxval=12)
        if tool not in self.tools:
            raise gcmd.error(f'T{tool} is outside this calibration run.')
        self.clear(gcmd, native, tool, attached)
        if action == 'CAL_STOCK':
            operation = gcmd.get('OPERATION')
            if tool not in CAL_STOCK or self.plate_check or operation not in (
                    'HEAT', 'AUTO_CLEAN', 'MANUAL_CLEAN', 'WAIT_COOL'):
                raise gcmd.error('Choose a stock nozzle preparation action before probing.')
            if operation in ('AUTO_CLEAN', 'MANUAL_CLEAN'):
                self.heat_is_ready(tool)
            self.stock_action(operation, tool)
            self.owner.bed_z = toolhead.get_position()[2]
        elif action == 'CAL_PRESENT':
            if tool in CAL_STOCK:
                raise gcmd.error('Use the stock manual cleaning action for this tool.')
            self.present_aux()
            self.owner.bed_z = toolhead.get_position()[2]
        elif action == 'CAL_AUX_TEMP':
            mode = gcmd.get('MODE')
            if tool in CAL_STOCK or mode not in ('HOT', 'COOL', 'PROBE') or self.plate_check != (mode == 'PROBE'):
                raise gcmd.error('Choose the AUX temperature for the current calibration step.')
            self.aux_heat(tool, mode)
            self.owner.bed_z = toolhead.get_position()[2]
        elif action == 'CAL_PLATE':
            if tool != 1 or self.plate_check:
                raise gcmd.error('Use the first stock head for one plate removal check.')
            self.verify_probe_temperature(tool)
            self.with_probe(gcmd, tool, None, self.detect_plate)
        elif action == 'CAL_SAMPLE':
            try:
                self.sample(gcmd, tool, native)
            finally:
                if tool not in CAL_STOCK:
                    self.aux_off(tool)


AUX_SERVICE_VERSION = '0.1.4'
FILAMENT_QUEUE_HANDOFF = '0.1.0'
AUX_SERVICE_Z = 20.
AUX_SERVICE_MODES = ('LOAD', 'UNLOAD', 'REPRIME')
AUX_SERVICE_MATERIALS = (
    'PLA', 'PLA-CF', 'PLA-WOOD', 'PETG', 'PETG-CF', 'PETG-GF', 'ABS', 'ABS-GF',
    'ASA', 'ASA-CF', 'TPU', 'PVA', 'PC', 'PC-CF', 'PC-GF', 'PA', 'PA-CF',
    'PA-GF', 'PA6', 'PA6-CF', 'PA6-GF', 'PAHT-CF', 'OTHER',
)
AUX_RECIPES = {
    'FEED': 'INNER_MANUAL_FEED_STAGE_EXTRUDE',
    'FLUSH': 'INNER_FLUSH_FILAMENT',
    'UNLOAD': 'CONTROL_RETRACT_ACTION',
}


def aux_e_recipe(script, stage):
    # The factory template is rendered against the selected head's real nozzle
    # and material. Only validated relative feeder moves reach the motion queue.
    moves = []
    relative = False
    ignored_flush = {'M400', 'M104 S0', 'M106 S255', 'M107', 'G4 P5000',
                     'INNER_CUTOFF_BASE_DISCARD', 'INNER_DISCARD_FILAMENT_BASE_DISCARD',
                     'INNER_ROUGHLY_CLEAN_NOZZLE_BASE_DISCARD ACTION=1',
                     'INNER_ROUGHLY_CLEAN_NOZZLE_BASE_DISCARD ACTION=2'}
    for raw in script.splitlines():
        line = raw.split('#', 1)[0].split(';', 1)[0].strip()
        if not line:
            continue
        if line == 'M83':
            relative = True
            continue
        if stage in ('FEED', 'FLUSH') and re.fullmatch(r'M109 S[0-9]+(?:\.[0-9]+)?', line):
            continue
        if stage == 'FLUSH' and line in ignored_flush:
            continue
        retract = re.fullmatch(r'_CLIENT_RETRACT LENGTH=([0-9]+(?:\.[0-9]+)?)', line)
        if stage == 'FLUSH' and relative and retract:
            moves.append((-float(retract[1]), 2100.))
            continue
        motion = re.fullmatch(r'G1 E([+-]?[0-9]+(?:\.[0-9]+)?) F([0-9]+(?:\.[0-9]+)?)', line)
        if not relative or motion is None:
            raise ValueError(f'Unexpected command in factory {stage.lower()} recipe: {line}')
        moves.append(tuple(float(value) for value in motion.groups()))
    if (not moves or sum(abs(distance) for distance, _ in moves) > 300.
            or any(not 0. < abs(distance) <= 100. or not 0. < rate <= 6000.
                   for distance, rate in moves)
            or (stage == 'UNLOAD' and (not any(distance > 0 for distance, _ in moves)
                                      or sum(distance for distance, _ in moves) >= 0.))):
        raise ValueError(f'The factory {stage.lower()} recipe is outside the attended AUX motion limits.')
    return tuple(moves)


class AuxFilamentService(OffsetCalibration):
    def __init__(self, owner, mode, tool, temperature, material):
        super().__init__(owner, mode, temperature, (tool,))
        self.tool = tool
        self.short_only = mode == 'REPRIME'
        if self.short_only:
            self.mode = 'LOAD'
        self.material = material
        self.feed_stage = 'prepare'
        self.reprime_done = False
        self.recipes = {}
        self.feed_limits = None
        self.stock_targets.clear()
        self.bed_target = 0.

    def expected_main_state(self):
        return 0

    def preflight(self):
        head = self.printer.lookup_object(calibration_name(self.tool))
        mcu = self.printer.lookup_object(f'mcu aux{self.tool - 5}', None)
        heater = head.get_heater()
        material = 'PLA' if self.material == 'PLA-WOOD' else self.material
        subtype = 'Wood' if self.material == 'PLA-WOOD' else 'generic'
        database = self.printer.lookup_object('filament_parameters')
        profile = database.get_filament_parameters(
            'generic', material, subtype, head.nozzle_diameter, head.nozzle_volume_type)
        if self.aux_temp is None:
            if material == 'OTHER':
                raise self.printer.command_error('Enter a temperature override for this material.')
            self.aux_temp = profile.get(f'{self.mode.lower()}_temp')
        if type(self.aux_temp) not in (int, float) or not math.isfinite(self.aux_temp):
            raise self.printer.command_error('The factory profile has no valid service temperature.')
        self.verify_initial()
        if (mcu is None or head.extruder_stepper is None
                or head.extruder_stepper.stepper.get_mcu() is not mcu
                or heater.sensor.mcu_adc.get_mcu() is not mcu):
            raise self.printer.command_error(f'T{self.tool} motor and heater must resolve to the same remapped AUX MCU.')
        if self.aux_temp - 5. < heater.min_extrude_temp:
            raise self.printer.command_error(f'Choose a filament temperature that permits T{self.tool} extrusion.')
        if not all(math.isfinite(value) and value > 0. for value in (
                head.nozzle_diameter, head.max_e_dist, head.max_e_velocity)):
            raise self.printer.command_error(f'T{self.tool} extrusion limits could not be verified.')
        stock = [self.printer.lookup_object(calibration_name(tool)) for tool in CAL_STOCK]
        aux_steps = head.extruder_stepper.stepper.get_step_dist()
        if not any(math.isclose(aux_steps, item.extruder_stepper.stepper.get_step_dist(), rel_tol=1e-6)
                   for item in stock if item.extruder_stepper is not None):
            raise self.printer.command_error(f'T{self.tool} feed gearing disagrees with the stock extruders.')
        self.feed_limits = tuple(min(getattr(item, axis) for item in stock)
                                 for axis in ('max_e_dist', 'max_e_velocity', 'max_e_accel'))
        if not all(math.isfinite(value) and value > 0. for value in self.feed_limits):
            raise self.printer.command_error('The factory extrusion limits are unavailable.')
        index = self.tool - 1
        name = calibration_name(self.tool)
        soft = profile.get('is_soft') is True or material == 'TPU'
        self.reprime_rigid = profile.get('is_soft') in (False,0) and not soft
        if self.short_only and (head.nozzle_diameter != 0.4 or not self.reprime_rigid or material == 'OTHER'):
            raise self.printer.command_error('Re-prime requires rigid filament and a 0.4 mm nozzle.')
        context = {'params': {'TEMP': self.aux_temp, 'SOFT': int(soft),
                              'NOZZLE_DIAMETER': head.nozzle_diameter, 'EXTRUDER': index},
                   'printer': {'toolhead': {'extruder': name}, 'print_stats': {'state': 'standby'},
                               name: {'extruder_index': index, 'nozzle_diameter': head.nozzle_diameter,
                                      'nozzle_volume_type': head.nozzle_volume_type, 'printing_e_pos': 0.},
                               'print_task_config': {'filament_type': {index: material},
                                                     'filament_sub_type': {index: subtype},
                                                     'filament_soft': {index: soft}}}}
        for stage in ('FEED', 'FLUSH') if self.mode == 'LOAD' else ('UNLOAD',):
            macro = self.printer.lookup_object(f'gcode_macro {AUX_RECIPES[stage]}', None)
            if macro is None or not callable(getattr(macro.template, 'render', None)):
                raise self.printer.command_error(f'The factory {stage.lower()} macro is unavailable.')
            self.recipes[stage] = aux_e_recipe(macro.template.render(context), stage)
        if self.short_only:
            feed, flush = self.recipes['FEED'], self.recipes['FLUSH']
            if (len(feed)!=1 or feed[0][0]!=70. or len(flush)!=2 or flush[0][0]!=80. or flush[1][0]!=-10.):
                raise self.printer.command_error('Check the factory feed and Prime10 retract before re-prime.')

    def begin(self):
        self.extend_lease()
        self.timer = self.reactor.register_timer(self.watchdog, self.reactor.monotonic() + .20)
        if set(self.toolhead.get_status(self.reactor.monotonic())['homed_axes']) != set('xyz'):
            self.factory_call(lambda unused: self.gcode.run_script_from_command('G28'),
                              self.command('PREHOMING'), timeout=120.)
        self.phase = 'filament service'

    def filament_action(self, action, gcmd, toolhead, native, tools, attached):
        self.check_lease()
        if action == 'FILAMENT_FINISH':
            if (attached is not None or self.owner.test_aux_tool is not None or self.owner.lift != 'UP'
                    or self.owner.active_dock is not None or self.feed_stage != 'wipe'):
                raise gcmd.error('Finish the hot wipe and park the AUX tool before ending filament service.')
            self.stop_and_exit()
            if self.reprime_done:
                prime = self.owner.print_demo.prime
                if prime.blocked or self.printer.is_shutdown():
                    raise gcmd.error('Re-prime interrupted')
                prime.pending.add(self.tool)
            return
        tool = gcmd.get_int('TOOL', minval=5, maxval=12)
        if tool != self.tool or set(native['homed_axes']) != set('xyz'):
            raise gcmd.error('Filament service requires the selected tool and a valid XYZ home.')
        self.clear(gcmd, native, tool, attached)
        if not self.owner.bed_clear(native, toolhead.get_position()[2], minimum_z=AUX_SERVICE_Z):
            raise gcmd.error('Filament service requires the bed at machine Z20 or lower.')
        if action == 'FILAMENT_PRESENT':
            if self.feed_stage != 'prepare':
                raise gcmd.error('The head has already been presented.')
            self.factory_call(lambda unused: self.move_front(*CAL_FRONT, self.owner.bed_z),
                              self.command('MANUAL_CLEAN'), timeout=50.)
            self.feed_stage = 'presented'
        elif action == 'FILAMENT_HEAT':
            if self.feed_stage != 'presented':
                raise gcmd.error('Present the verified tool over the front of the bed before heating.')
            self.verify_service_position(gcmd, toolhead)
            self.aux_heat(tool, 'HOT')
            self.feed_stage = 'heated'
        elif action == 'FILAMENT_FEED':
            self.verify_service_position(gcmd, toolhead)
            self.heat_is_ready(tool)
            step = gcmd.get('STEP')
            if self.short_only != (step == 'REPRIME'):
                raise gcmd.error('Unexpected feed operation for the armed service.')
            if step == 'REPRIME':
                head = self.printer.lookup_object(calibration_name(tool))
                if (self.mode != 'LOAD' or self.feed_stage != 'heated' or head.nozzle_diameter != 0.4
                        or not self.reprime_rigid or self.material == 'OTHER'):
                    raise gcmd.error('Re-prime requires a heated 0.4 mm head with rigid filament.')
                feed, flush = self.recipes['FEED'], self.recipes['FLUSH']
                if (len(feed)!=1 or feed[0][0]!=70. or len(flush)!=2 or flush[0][0]!=80. or flush[1][0]!=-10.):
                    raise gcmd.error('Unexpected Prime10 service recipe')
                prime = self.owner.print_demo.prime
                prime.short_begin(tool)
                try:
                    self.run_e_moves(gcmd, ((10.,feed[0][1]),(15.,flush[0][1]),flush[1]))
                    prime.short_end(tool,True,parked=False)
                    self.reprime_done = True
                    self.feed_stage = 'loaded'
                except BaseException:
                    prime.short_end(tool,False)
                    raise
                return
            moves, next_stage = self.motion_plan(step)
            self.run_e_moves(gcmd, moves)
            self.feed_stage = next_stage
        elif action == 'FILAMENT_STAGE_WIPE':
            if self.feed_stage != 'removed' and self.feed_stage != 'loaded':
                raise gcmd.error('Complete the filament operation before the hot wipe.')
            self.heat_is_ready(tool)
            bank = tool_dock(tool)
            stock = tools[(tool - 1) % len(STOCK_NAMES)][0]
            direction = 1 if stock.grab_dir else -1
            x = gcmd.get_float('X') + direction * (stock.horizontal_move_x - stock.retract_x_dist)
            y = self.owner.safe_y[bank]
            start_y = toolhead.get_position()[1]
            moves = [(x, start_y, 120.), (x, y, 120.)]
            self.owner.verify_path(gcmd, toolhead, native, moves)
            for px, py, speed in moves:
                toolhead.manual_move([px, py], speed)
            toolhead.wait_moves()
            self.feed_stage = 'wipe'

    def verify_service_position(self, gcmd, toolhead):
        if any(abs(actual - target) > .01 for actual, target in zip(toolhead.get_position()[:2], CAL_FRONT)):
            raise gcmd.error('Filament feed is restricted to machine X135/Y5 with both racks UP.')

    def motion_plan(self, step):
        if self.mode == 'LOAD':
            if self.feed_stage in ('heated', 'feed_check') and step == 'FEED':
                return self.recipes[step], 'feed_check'
            if self.feed_stage == 'feed_check' and step == 'FLUSH':
                return self.recipes[step], 'loaded'
        elif self.feed_stage == 'heated' and step == 'UNLOAD':
            return self.recipes[step], 'removed'
        raise self.printer.command_error('This feed action is out of sequence.')

    def run_e_moves(self, gcmd, moves):
        head = self.toolhead
        old_head = head.get_extruder()
        old_e = head.get_position()[3]
        gm = self.printer.lookup_object('gcode_move')
        old_base_e = gm.base_position[3]
        selected = self.printer.lookup_object(calibration_name(self.tool))
        if self.aux_tool != self.tool or not selected.get_heater().can_extrude:
            raise gcmd.error(f'T{self.tool} has not reached its allowed extrusion temperature.')
        if self.printer.lookup_object('u1dd_bench').tools.get(self.tool - 1) is not selected:
            raise gcmd.error(f'T{self.tool} does not match the remapped AUX extruder.')
        self.validate_aux_sensor(self.tool, self.reactor.monotonic())
        head.flush_step_generation()
        old_limits = (selected.max_e_dist, selected.max_e_velocity, selected.max_e_accel)
        try:
            # Stock rate/acceleration are scoped to this stationary OEM recipe.
            # Restore the bench limits before returning control to the caller.
            selected.max_e_dist, selected.max_e_velocity, selected.max_e_accel = self.feed_limits
            head.set_extruder(selected, selected.last_position)
            e = head.get_position()[3]
            for distance, mm_per_minute in moves:
                remaining = abs(distance)
                rate = min(mm_per_minute / 60., selected.max_e_velocity)
                while remaining > 1e-7:
                    self.check_lease()
                    self.heat_is_ready(self.tool)
                    self.validate_aux_sensor(self.tool, self.reactor.monotonic())
                    step = min(remaining, selected.max_e_dist)
                    e += math.copysign(step, distance)
                    head.manual_move([None, None, None, e], rate)
                    remaining -= step
            head.wait_moves()
        finally:
            try:
                if not self.printer.is_shutdown():
                    head.flush_step_generation()
            finally:
                selected.max_e_dist, selected.max_e_velocity, selected.max_e_accel = old_limits
                head.set_extruder(old_head, old_e)
                gm.reset_last_position()
                gm.base_position[3] = old_base_e


class LiveDock2:
    def __init__(self, manual):
        self.manual = manual
        self.printer = manual.printer
        self.reactor = self.printer.get_reactor()
        self.gcode = manual.gcode
        self.token = None
        self.lift = None
        self.active_dock = None
        self.next_lift = None
        self.staged_dock = None
        self.safe_y = {}
        self.seated = {}
        self.bed_z = None
        self.internal = False
        self.connected = False
        self.test_aux_tool = None
        self.cross = None
        self.calibration = None
        config_dir = os.path.dirname(self.printer.get_start_args()['config_file'])
        self.manual_marker = os.path.join(config_dir, 'snapmaker', 'u1x12_manual_attachment.lock')
        self.manual_state = 'idle'
        self.manual_transfer = None
        self.print_frame = None
        self.demo_latch = None
        try:
            os.lstat(self.manual_marker)
        except FileNotFoundError:
            pass
        except OSError:
            self.manual_state = 'recovery'
        else:
            self.manual_state = 'recovery'
        self.gcode.register_command('UX_DOCK_BED_CLEAR', self.stage_manual_bed,
                                    desc='Stage a referenced bed for manual dock travel')
        self.gcode.register_command(COMMAND, self.command, desc='Supervised toolchange test')
        self.gcode.register_command('X12_PRINT_BEGIN', self.reject_draft_profile,
                                    desc='Reject the earlier draft X12 Orca profile')
        from .u1x12_print_demo import AttendedPrint
        self.print_demo = AttendedPrint(self)
        self.printer.register_event_handler('klippy:ready', self.connect)
        self.printer.register_event_handler('stepper_enable:motor_off', self.invalidate_manual_position)
        self.printer.lookup_object('webhooks').register_endpoint(
            'u1x12_dock2_test/live_status', self.read_toolchange_status)
        webhooks = self.printer.lookup_object('webhooks')
        webhooks.register_endpoint('u1x12_dock2_test/calibration_lease', self.calibration_lease)
        webhooks.register_endpoint('u1x12_dock2_test/calibration_abort', self.calibration_abort)


    def reject_draft_profile(self, gcmd):
        raise gcmd.error('Use the prepared attended X12 G-code export.', action='cancel')

    def verify_demo_carriage(self, expected, latch=None):
        # The head-side signals distinguish latch and release. The certified
        # dock path and the attendant establish where the released head went.
        if latch is None:
            latch = self.demo_latch
        def check():
            if self.printer.is_shutdown() or self.manual_state == 'recovery':
                raise self.printer.command_error('The attended AUX exchange was stopped.')
        latch.wait_carriage(expected, self.reactor.monotonic(), check)

    def select_stock_for_filament(self, gcmd):
        if self.token is not None:
            raise gcmd.error('Finish the current carriage session before starting filament service.')
        bench = self.printer.lookup_object('u1dd_bench', None)
        head = self.printer.lookup_object('toolhead')
        if bench is None or not bench.is_bench(head.get_extruder()):
            return
        # Fluidd can leave a logical bench head selected. Restore the actual
        # stock head reported by all stock pins before calling any XYZ motion.
        active = []
        now = self.reactor.monotonic()
        for name in STOCK_NAMES:
            stock = self.printer.lookup_object(name)
            report = stock.get_status(now)
            pins = (report['park_pin'], report['active_pin'], report['grab_valid_pin'])
            if any(type(pin) is not bool for pin in pins) or report['activating_move'] is not False:
                raise gcmd.error('Stock attachment sensors must agree before leaving bench selection.')
            if report['state'] == 'ACTIVATE' and pins == (False, True, True):
                active.append(stock)
            elif report['state'] != 'PARKED' or pins != (True, False, False):
                raise gcmd.error('Inspect the stock tool attachments before filament service.')
        if len(active) > 1:
            raise gcmd.error('Stock heads report conflicting attachments.')
        stock = active[0] if active else self.printer.lookup_object('extruder')
        if not bench.route_activation(stock, gcmd) or head.get_extruder() is not stock:
            raise gcmd.error('Could not restore verified stock selection from the bench.')

    def calibration_lease(self, web_request):
        session = web_request.get_str('session', '')
        cal = self.calibration
        if cal is None and self.token is None and re.fullmatch('[0-9a-f]{32}', session):
            web_request.send({'active': False, 'session': session})
            return
        if cal is None or session != self.token:
            web_request.send({'active': False})
            return
        cal.extend_lease()
        web_request.send({'active': True, 'heating': cal.heating_health, 'error': cal.failure})

    def calibration_abort(self, web_request):
        cal = self.calibration
        if cal is None or web_request.get_str('session', '') != self.token:
            web_request.send({'active': False})
            return
        cal.fail('Calibration stopped. Inspect the carriage and docks before release.')
        web_request.send({'active': True})

    def invalidate_manual_position(self, *_args):
        if self.manual_state != 'idle':
            self.manual_state = 'recovery'

    def connect(self):
        if self.connected:
            return
        toolhead = self.printer.lookup_object('toolhead')
        kin = toolhead.get_kinematics()
        for obj in (toolhead, kin):
            setter = obj.set_position

            def guarded_set(*args, original=setter, **kwargs):
                if self.calibration is not None:
                    if self.calibration.window is not None:
                        position = args[0] if args else kwargs.get('newpos')
                        axes = args[1] if len(args) > 1 else kwargs.get('homing_axes', ())
                        if axes or position is None:
                            raise self.printer.command_error('Homing is locked during nozzle probing')
                        self.calibration.validate_position(position, e=position[3])
                        return original(*args, **kwargs)
                    if self.calibration.allows_motion():
                        return original(*args, **kwargs)
                if self.token is not None or self.manual_state == 'recovery':
                    raise self.printer.command_error('Finish or release the toolchange test before resetting position')
                return original(*args, **kwargs)

            obj.set_position = guarded_set
        check = kin.check_move

        def guarded_move(move):
            if self.manual_state == 'recovery':
                raise self.printer.command_error('Verify the AUX carriage is clear before manual tool recovery.')
            if self.print_demo.armed:
                self.print_demo.guard_move(move)
                return check(move)
            if self.calibration is not None:
                self.calibration.check_lease()
                if self.calibration.window is not None:
                    self.calibration.validate_position(move.end_pos, e=move.end_pos[3])
                    return check(move)
                if self.calibration.allows_motion():
                    return check(move)
            if self.token is not None:
                if not self.internal or self.lift == 'MOVING':
                    raise self.printer.command_error('Toolchange test owns carriage movement')
                if move.axes_d[2] or move.axes_d[3]:
                    raise self.printer.command_error('The toolchange test permits X/Y only')
                if self.lift == 'DOWN' and move.end_pos[1] > self.seated[self.active_dock] + 1e-6:
                    raise self.printer.command_error(f'The carriage cannot pass Dock {self.active_dock} seated Y')
            return check(move)

        kin.check_move = guarded_move
        bench = self.printer.lookup_object('u1dd_bench')
        guard_aux_temperature = bench._guard_temperature

        def guarded_aux_temperature(index, degrees):
            if (self.print_demo.armed and self.print_demo.aux_authorization == (index, degrees)
                    and 0. < degrees <= min(bench.heat_limit, bench.armed_limits[index])):
                return
            return guard_aux_temperature(index, degrees)

        bench._guard_temperature = guarded_aux_temperature
        guard_aux_move = bench.check_move

        def guarded_aux_motion(head, newpos):
            demo = self.print_demo
            if demo.phase == 'printing' and head.get_extruder() is demo.frames[demo.active][0]:
                return
            if demo.phase == 'exchange' and self.internal and newpos[3] == head.get_position()[3]:
                return
            return guard_aux_move(head, newpos)

        bench.check_move = guarded_aux_motion
        heaters = self.printer.lookup_object('heaters')
        for name in heaters.get_all_heaters():
            heater = heaters.lookup_heater(name.split()[-1])
            original_set_temp = heater.set_temp

            def guarded_temperature(degrees, original=original_set_temp):
                if degrees != 0 and self.manual_state != 'idle' and not self.print_demo.armed:
                    raise self.printer.command_error('Finish or recover the cold AUX Toolheads session before heating.')
                return original(degrees)

            heater.set_temp = guarded_temperature
        self.connected = True

    @property
    def clear_y(self):
        return self.safe_y.get(self.staged_dock)

    def bed_clear(self, native, z, *, minimum_z=DOCK_BED_Z):
        if 'z' in native['homed_axes']:
            return minimum_z <= z <= native['axis_maximum'][2] + 1e-6
        return False

    def stage_manual_bed(self, gcmd):
        if (self.token is not None or self.manual_state != 'idle' or self.calibration is not None
                or self.print_demo.armed or not self.connected):
            raise gcmd.error('Finish the current operation before staging the bed.')
        head, native, _, _ = self.ready(gcmd, require_xy=False)
        if 'z' not in native['homed_axes']:
            raise gcmd.error('Home Z before lowering a dock.')
        self.stage_bed(gcmd, head, native)
        head.wait_moves()
        end = head.get_status(self.reactor.monotonic())
        if not self.bed_clear(end, head.get_position()[2]):
            raise gcmd.error('Bed clearance lost. Dock descent blocked.')

    def stage_bed(self, gcmd, toolhead, native, *, minimum_z=DOCK_BED_Z):
        if self.bed_clear(native, toolhead.get_position()[2], minimum_z=minimum_z):
            return
        if 'z' not in native['homed_axes']:
            raise gcmd.error('Home Z before lowering a dock.')
        if (not native['axis_minimum'][2] <= toolhead.get_position()[2] < minimum_z <= native['axis_maximum'][2]
                or toolhead.get_kinematics().rails[2].get_homing_info().positive_dir is not True):
            raise gcmd.error(f'Could not verify the downward bed move to machine Z{minimum_z:g}.')
        toolhead.manual_move([None, None, minimum_z], 10.0)
        toolhead.wait_moves()
        native = toolhead.get_status(self.reactor.monotonic())
        if not self.bed_clear(native, toolhead.get_position()[2], minimum_z=minimum_z):
            raise gcmd.error(f'The bed did not reach machine Z{minimum_z:g}.')

    def read_toolchange_status(self, web_request):
        eventtime = self.reactor.monotonic()
        status = {'webhooks': {'state': self.printer.get_state_message()[1]}}
        try:
            if status['webhooks']['state'] == 'ready':
                status[OBJECT] = self.get_status(eventtime)
                # Match the fields used by the current lift-readiness checks.
                fields = {
                    'print_stats': ('state',),
                    'pause_resume': ('is_paused',),
                    'virtual_sdcard': ('is_active',),
                    'idle_timeout': ('state',),
                    'u1x12_dock_motion': ('armed', 'busy'),
                    'u1x8_adock_preview': ('armed', 'simulated_tool'),
                }
                for name, keys in fields.items():
                    provider = self.printer.lookup_object(name, None)
                    get_status = getattr(provider, 'get_status', None)
                    values = get_status(eventtime) if callable(get_status) else {}
                    status[name] = {key: values.get(key) for key in keys}
                status['webhooks']['state'] = self.printer.get_state_message()[1]
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as exc:
            web_request.send({'error': 'Could not read live toolchange state. ' + str(exc)})
            return
        web_request.send({'eventtime': eventtime, 'status': status,
                          'manual_token': self.token if self.manual_state == 'holding' else None})

    def sync_manual_marker(self):
        fd = os.open(os.path.dirname(self.manual_marker), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def begin_manual_session(self):
        # Leave a durable interlock before a manual operation can pick up an AUX head.
        self.manual_state = 'recovery'
        fd = os.open(self.manual_marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        self.sync_manual_marker()
        self.manual_state = 'active'

    def finish_manual_session(self):
        self.manual_state = 'recovery'
        try:
            os.unlink(self.manual_marker)
        except FileNotFoundError:
            pass
        self.sync_manual_marker()
        self.manual_state = 'idle'
        self.manual_transfer = None
        self.print_frame = None


    def get_status(self, eventtime):
        # The native token is rechecked when taking control; status is read-only.
        info = {'revision': REVISION, 'dock_z_guard': 'z7.1',
                'armed': self.token is not None or self.manual_state == 'recovery', 'lift': self.lift,
                'active_dock': self.active_dock, 'staged_dock': self.staged_dock, 'clear_y': self.clear_y,
                'xy': None, 'stock': None, 'ready': False, 'home_xy_needed': False, 'reason': None,
                'bed_reference': False, 'wrap_sweep': True, 'cold_wipe_test': True, 'cold_wipe_rear_margin_mm': WIPE_MARGIN_Y, 'cold_wipe_brush_pattern': 'diagonal', 'cold_wipe_percent': 100,
                'cold_wipe_min_z_mm': WIPE_BED_Z,
                'cold_wipe_brush_speed_mm_s': WIPE_BRUSH_SPEED,
                'cold_wipe_brush_accel_mm_s2': WIPE_BRUSH_ACCEL}
        info.update(offset_calibration=CAL_VERSION, offset_sample=None, offset_saved=None, offset_plate_check=False,
                    filament_service=AUX_SERVICE_VERSION, filament_target=None,
                    filament_queue_handoff=FILAMENT_QUEUE_HANDOFF,
                    manual_exchange='0.1.0', manual_state=self.manual_state,
                    demo_latch='0.1.0',
                    attended_print='0.1.0',
                    manual_tool=self.test_aux_tool if self.manual_state == 'holding' else None,
                    print_frame=self.print_frame if self.manual_state == 'holding' else None)
        if self.manual_state == 'recovery':
            info['reason'] = 'Verify the AUX carriage is clear before manual tool recovery.'
            return info
        if self.calibration is not None:
            info.update(offset_sample=self.calibration.result, offset_plate_check=self.calibration.plate_check,
                        offset_saved=self.calibration.saved_result, offset_error=self.calibration.failure)
            if isinstance(self.calibration, AuxFilamentService):
                info['filament_target'] = self.calibration.aux_temp
        if self.cross is not None:
            info.update(cross_step=self.cross['step'], cross_clear_y=self.cross_clearance(),
                        dock_lifts=dict(self.cross['positions']))
        try:
            # The interlock owns XY. The manual helper still checks real queue
            # completion and machine state while IdleTimeout is settling.
            toolhead, native, _, attached, _ = self.manual.inspect(
                eventtime, allow_settling=self.token is not None,
                allow_calibration=self.calibration is not None)
            if not self.connected:
                raise ValueError('Toolchange motion interlock is initializing')
            if toolhead.get_kinematics().ignore_check_move_limit is not False:
                raise ValueError('Normal travel limits must be enabled')
            info['stock'] = None if attached is None else attached + 1
            if not set('xy').issubset(native['homed_axes']):
                info['home_xy_needed'] = True
                raise ValueError('Home X/Y before the toolchange test')
            position = toolhead.get_position()
            if not all(math.isfinite(value) for value in position[:3]):
                raise ValueError('The machine coordinates are unavailable')
            clear_bed = self.bed_clear(native, position[2])
            info['bed_reference'] = 'z' in native['homed_axes'] or clear_bed
            if self.token is not None and self.seated and (
                    not clear_bed or abs(position[2] - self.bed_z) > 1e-6):
                raise ValueError('The verified bed clearance changed during the toolchange test.')
            info.update(xy=position[:2], stock=None if attached is None else attached + 1, ready=True,
                        xy_min=list(native['axis_minimum'][:2]), xy_max=list(native['axis_maximum'][:2]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            info['reason'] = str(exc)
        return info

    def ready(self, gcmd, *, require_xy=True):
        if self.print_demo.armed and self.print_demo.stock_switch:
            return self.print_demo.stock_window()
        toolhead, native, tools, attached, _ = self.manual.inspect(
            self.reactor.monotonic(), allow_settling=self.token is not None,
            allow_calibration=self.calibration is not None)
        if not self.connected:
            raise gcmd.error('Toolchange motion interlock is initializing')
        if require_xy and not set('xy').issubset(native['homed_axes']):
            raise gcmd.error('Home X/Y before the toolchange test')
        if toolhead.get_kinematics().ignore_check_move_limit is not False:
            raise gcmd.error('Normal travel limits must be enabled')
        preview = self.printer.lookup_object('u1x8_adock_preview', None)
        if (self.printer.lookup_object('u1x8_adock_y_guard', None) is not None
                or (preview is not None
                    and (preview.bench_z is not None or preview.simulated_tool is not None))):
            raise gcmd.error('Exit the fixed fixture and disarm AUX dry-run mode')
        if self.calibration is not None:
            self.calibration.check_lease()
            self.calibration.verify_targets(self.reactor.monotonic())
        else:
            self.require_heaters_off(gcmd)
        pos = toolhead.get_position()
        if not all(math.isfinite(value) for value in pos[:3]):
            raise gcmd.error('The machine coordinates are unavailable')
        if self.bed_z is not None and abs(pos[2] - self.bed_z) > 1e-6:
            raise gcmd.error('The bed position changed during the test')
        return toolhead, native, tools, attached

    def require_heaters_off(self, gcmd):
        heaters = self.printer.lookup_object('heaters')
        now = self.reactor.monotonic()
        for key in heaters.get_all_heaters():
            if heaters.lookup_heater(key.split()[-1]).get_status(now)['target'] != 0:
                raise gcmd.error('Set heater targets to zero before moving or recovering AUX tools.')

    def verify_path(self, gcmd, toolhead, native, moves):
        previous = list(toolhead.get_position())
        travel_min = native['axis_minimum']
        travel_max = native['axis_maximum']
        for x, y, speed in moves:
            if (not all(math.isfinite(value) for value in (x, y, speed))
                    or speed <= 0 or not travel_min[0] <= x <= travel_max[0]
                    or not travel_min[1] <= y <= travel_max[1]):
                raise gcmd.error('A measured AUX station or its latch path is outside XY travel')
            following = [x, y, *previous[2:]]
            toolhead.check_move(following, speed, last_position=previous)
            previous = following

    def wrap_sweep(self, gcmd, toolhead, native, tools, attached):
        tool = gcmd.get_int('TOOL', minval=1, maxval=12)
        percent = gcmd.get_int('PERCENT')
        stock_tool = tool <= len(STOCK_NAMES)
        expected_stock = tool - 1 if stock_tool else None
        expected_aux = None if stock_tool else tool
        if (self.lift != 'UP' or self.active_dock is not None or self.staged_dock != tool_dock(tool)
                or percent not in PERCENTS
                or attached != expected_stock or self.test_aux_tool != expected_aux):
            raise gcmd.error('Attach the selected tool and verify both docks UP before sweeping.')
        start_x, start_y = toolhead.get_position()[:2]
        if not stock_tool and abs(start_y - self.clear_y) > 1e-6:
            raise gcmd.error('Begin the sweep at the verified AUX withdrawal point.')

        limits = self.manual.jog_limits(toolhead, native, tools)
        margin = 5.0
        left, front = limits[0] + margin, limits[1] + margin
        right, rear = limits[2] - margin, limits[3] - margin
        if not (left < right and front < rear and limits[0] <= start_x <= limits[2]):
            raise gcmd.error('The manual travel limits do not contain the bed sweep.')
        middle = (front + rear) / 2
        points = [(left, front), (right, front), (left, middle), (right, middle),
                  (left, rear), (right, rear)]
        if tool == 8:
            points.reverse()

        # Leave a rear approach along its own X before crossing the width of the bed.
        entry_y = min(start_y, rear)
        if entry_y < start_y:
            points.insert(0, (start_x, entry_y))
        points.append((start_x, entry_y))
        end_y = entry_y if stock_tool else start_y
        if end_y != entry_y:
            points.append((start_x, end_y))

        max_velocity, acceleration = toolhead.get_max_velocity()
        stock = tools[(tool - 1) % len(STOCK_NAMES)][0]
        rate = min(max_velocity, stock.fast_move_speed * percent / 100.)
        sweep_accel = min(acceleration, stock.switch_accel)
        if not math.isfinite(sweep_accel) or sweep_accel <= 0:
            raise gcmd.error('The carriage acceleration is unavailable.')
        moves = [(x, y, rate) for x, y in points]
        self.verify_path(gcmd, toolhead, native, moves)
        try:
            toolhead.set_accel(sweep_accel)
            for x, y, speed in moves:
                toolhead.manual_move([x, y], speed)
            toolhead.wait_moves()
        finally:
            toolhead.set_accel(acceleration)
        actual_x, actual_y = toolhead.get_position()[:2]
        if abs(actual_x - start_x) > 1e-6 or abs(actual_y - end_y) > 1e-6:
            raise gcmd.error('Carriage did not return to the verified sweep exit.')

    def aux_move(self, gcmd, toolhead, native, stock, withdraw_y=None):
        path = gcmd.get('PATH')
        x = gcmd.get_float('X')
        percent = gcmd.get_int('PERCENT')
        if percent not in PERCENTS or path not in ('PICK', 'PLACE'):
            raise gcmd.error('Use a stock speed preset and an explicit pickup or place path')
        scale = percent / 100.
        direction = 1 if stock.grab_dir else -1
        points = make_path(path, x, self.seated[self.active_dock], self.clear_y, direction, stock.inser_buffer_dist,
                           stock.horizontal_move_x, stock.retract_x_dist, stage_at_clear_y=True)
        if withdraw_y is not None and withdraw_y < points[-1][2]:
            points.append(('withdraw', points[-1][1], withdraw_y))
        speed = {'insert': stock.slow_move_speed, 'unlatch': stock.slow_move_speed,
                 'latch': stock.grab_speed, 'relieve': stock.grab_speed}
        moves = [(px, py, scale * speed.get(label, stock.fast_move_speed)) for label, px, py in points]
        if toolhead.get_position()[1] > self.clear_y + 1e-6:
            raise gcmd.error(f'Withdraw to machine Y{self.clear_y:g} before aligning to a station')
        self.verify_path(gcmd, toolhead, native, moves)
        _, acceleration = toolhead.get_max_velocity()
        try:
            toolhead.set_accel(min(acceleration, stock.switch_accel))
            # Like the stock path, leave junction speeds to Klipper lookahead.
            # Keep the calibrated waypoints and the individual insertion/latch speeds.
            for mx, my, rate in moves:
                toolhead.manual_move([mx, my], rate)
            toolhead.wait_moves()
        finally:
            toolhead.set_accel(acceleration)
        if any(abs(actual - target) > .001 for actual, target in zip(toolhead.get_position()[:2], moves[-1])):
            raise gcmd.error('Auxiliary path did not finish at its commanded withdrawal position')

    def stock_move(self, gcmd, toolhead, native, stock, name, attached, tool):
        path = gcmd.get('PATH')
        percent = gcmd.get_int('PERCENT')
        if percent not in PERCENTS or path not in ('PICK', 'PARK'):
            raise gcmd.error('Use a stock speed preset and an explicit stock pickup or park')
        if (path == 'PICK' and attached is not None) or (path == 'PARK' and attached != tool - 1):
            raise gcmd.error('Stock head sensor state disagrees with the requested action')
        handler = getattr(stock, f'cmd_{path}_EXTRUDER', None)
        command = f'{path}_{name.upper()}'
        registered = self.gcode.ready_gcode_handlers.get(command)
        # Snapmaker's dispatcher wraps extended commands around the stock method.
        original = getattr(registered, '__closure__', None) or ()
        if (not callable(handler) or (registered != handler
                and not any(cell.cell_contents == handler for cell in original))):
            raise gcmd.error('The stock pickup or park handler is unavailable')
        names = ('fast_move_speed', 'slow_move_speed', 'grab_speed')
        native_rates = {key: getattr(stock, key) for key in names}
        if any(not math.isfinite(value) or value <= 0 for value in native_rates.values()):
            raise gcmd.error('Invalid stock toolchange speed')
        try:
            for key, rate in native_rates.items():
                setattr(stock, key, rate * percent / 100.)
            self.gcode.run_script_from_command(command)
            toolhead.wait_moves()
            # Confirm the OEM completed the pickup/park before crossing forward.
            _, _, _, found = self.ready(gcmd)
            if found != (tool - 1 if path == 'PICK' else None):
                raise gcmd.error('Stock sensors did not confirm the toolchange')
        finally:
            for key, rate in native_rates.items():
                setattr(stock, key, rate)
        self.move_forward(gcmd, toolhead, native, stock, self.clear_y, percent)

    def check_print_frame(self, tool, toolhead):
        from .u1x12_print_frame import check_stationary_frame

        try:
            self.print_frame = check_stationary_frame(self.printer, self.gcode, toolhead, tool)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as exc:
            # Keep the verified physical hold available for Detach either way.
            self.print_frame = {'tool': tool, 'verified': False, 'error': str(exc)}

    def move_forward(self, gcmd, toolhead, native, stock, limit, percent):
        x, y = toolhead.get_position()[:2]
        if y <= limit + 1e-6:
            return
        max_velocity, acceleration = toolhead.get_max_velocity()
        if any(not math.isfinite(value) or value <= 0 for value in
               (max_velocity, acceleration, stock.fast_move_speed, stock.switch_accel)):
            raise gcmd.error('Carriage speed or acceleration is unavailable for staging.')
        speed = min(max_velocity, stock.fast_move_speed * percent / 100.)
        stage_acceleration = min(acceleration, stock.switch_accel)
        self.verify_path(gcmd, toolhead, native, [(x, limit, speed)])
        try:
            toolhead.set_accel(stage_acceleration)
            toolhead.manual_move([None, limit], speed)
            toolhead.wait_moves()
        finally:
            toolhead.set_accel(acceleration)
        actual_x, actual_y = toolhead.get_position()[:2]
        if abs(actual_x - x) > 1e-6 or abs(actual_y - limit) > 1e-6:
            raise gcmd.error(f'Carriage did not reach staging Y{limit:g}.')

    def stage(self, gcmd, toolhead, native, tools):
        tool = gcmd.get_int('TOOL', minval=1, maxval=12)
        dock = tool_dock(tool)
        percent = gcmd.get_int('PERCENT')
        if self.lift != 'UP' or self.active_dock is not None or dock not in self.safe_y:
            raise gcmd.error(f'Both docks must be UP to stage for Dock {dock}.')
        if percent not in PERCENTS:
            raise gcmd.error('Select a stock speed preset for staging.')
        stock = tools[(tool - 1) % len(STOCK_NAMES)][0]
        self.move_forward(gcmd, toolhead, native, stock, self.safe_y[dock], percent)
        self.staged_dock = dock

    def command(self, gcmd):
        try:
            self.run(gcmd)
        except Exception as exc:
            cal = self.calibration
            if cal is not None and gcmd.get('TOKEN', None) == self.token:
                cal.fail(exc)
            if self.manual_state == 'active' and gcmd.get('TOKEN', None) == self.token:
                self.manual_state = 'recovery'
            if isinstance(exc, (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError)):
                raise gcmd.error(str(exc)) from None
            raise

    def reset(self):
        if self.calibration is not None:
            self.calibration.stop_and_exit()
            self.calibration = None
        self.token = self.lift = self.bed_z = self.active_dock = self.next_lift = self.staged_dock = None
        self.cross = None
        self.demo_latch = None
        self.safe_y.clear()
        self.seated.clear()

    def arm(self, gcmd, token, toolhead, native, tools):
        mask = gcmd.get_int('DOCKS', minval=0, maxval=3)
        low, high = native['axis_minimum'][1], native['axis_maximum'][1]
        # Validate the runtime stock approaches. Use their idle line rather
        # than the extra rear travel allowed by the manual teaching arrows.
        mode = gcmd.get('CALIBRATE', None)
        service = gcmd.get('SERVICE', None)
        manual = gcmd.get('MANUAL', None)
        demo = gcmd.get('LATCH_DEMO', None)
        if manual is not None and (manual != '1' or mask != 3 or mode is not None or service is not None):
            raise gcmd.error('Manual exchange requires both referenced AUX docks.')
        if demo is not None and (demo != '1' or mask != 3 or any(v is not None for v in (mode, service, manual))
                                 or gcmd.get('WIPE', None) is not None):
            raise gcmd.error('The attended latch test requires both referenced racks and a cold exchange.')
        if mode is None and service is None:
            self.manual.jog_limits(toolhead, native, tools)
        safe = {1: min(stock.y_idle_position for stock, _ in tools)}
        seated = {}
        for dock in (2, 3):
            safe_y = gcmd.get_float(f'D{dock}_CLEAR')
            pick_y = gcmd.get_float(f'D{dock}_SEAT')
            if not (mask & (1 << (dock - 2))):
                if safe_y != 0. or pick_y != 0.:
                    raise gcmd.error(f'Dock {dock} coordinates were supplied for an unused dock')
                continue
            if not low <= safe_y < pick_y <= high:
                raise gcmd.error(f'Dock {dock} Safe Y must be forward of Pick Y, both within XY travel')
            safe[dock] = safe_y
            seated[dock] = pick_y
        position = toolhead.get_position()
        if (self.token is not None or gcmd.get_int('CLEAR') != 1
                or any(not native['axis_minimum'][axis] <= position[axis] <= native['axis_maximum'][axis]
                       for axis in (0, 1))):
            raise gcmd.error('Start with both docks UP and the carriage inside machine XY travel.')
        if service is not None:
            if mode is not None or service not in AUX_SERVICE_MODES or mask != 3:
                raise gcmd.error('Filament service requires a valid mode and both referenced racks.')
            tool = gcmd.get_int('TOOL', minval=5, maxval=12)
            material = gcmd.get('MATERIAL')
            if material not in AUX_SERVICE_MATERIALS:
                raise gcmd.error('Choose the material loaded in the selected tool.')
            temp = None if gcmd.get('TEMP') == 'AUTO' else gcmd.get_int('TEMP', minval=170, maxval=300)
            if service == 'REPRIME' and temp is not None:
                raise gcmd.error('Use the assigned material profile for re-prime.')
            cal = AuxFilamentService(self, service, tool, temp, material)
            cal.preflight()
            self.test_aux_tool = None
            self.token, self.lift = token, 'UP'
            self.safe_y, self.seated, self.calibration = safe, seated, cal
            try:
                cal.begin()
                toolhead, native, tools, _ = self.ready(gcmd)
                self.manual.jog_limits(toolhead, native, tools)
                if set(native['homed_axes']) != set('xyz'):
                    raise gcmd.error('Home XYZ with a stock head before filament service.')
                cal.factory_call(lambda unused: self.stage_bed(gcmd, toolhead, native, minimum_z=AUX_SERVICE_Z),
                                 cal.command('PREHOMING'), timeout=30.)
                self.bed_z = toolhead.get_position()[2]
            except Exception as error:
                cal.fail(error)
                raise
            return
        if mode is not None:
            if mode not in ('PILOT', 'ALL') or mask != 3:
                raise gcmd.error('Calibration requires a valid mode and both referenced docks.')
            temp = gcmd.get_int('TEMP')
            if temp not in CAL_AUX_TEMPS:
                raise gcmd.error('Choose a supported AUX nozzle cleaning temperature.')
            self.test_aux_tool = None
            cal = OffsetCalibration(self, mode, temp, (1, 5, 9) if mode == 'PILOT' else range(1, 13))
            cal.preflight()
            self.token, self.lift = token, 'UP'
            self.safe_y, self.seated, self.calibration = safe, seated, cal
            try:
                cal.begin()
                toolhead, native, tools, _ = self.ready(gcmd)
                self.manual.jog_limits(toolhead, native, tools)
                if set(native['homed_axes']) != set('xyz'):
                    raise gcmd.error('The stock full home did not establish XYZ.')
                cal.factory_call(lambda unused: self.stage_bed(gcmd, toolhead, native, minimum_z=CAL_MIN_Z),
                                 cal.command('PREHOMING'), timeout=30.)
                self.bed_z = toolhead.get_position()[2]
            except Exception as error:
                cal.fail(error)
                raise
            return
        if demo is not None:
            latch = self.printer.lookup_object('u1x12_aux_latch', None)
            if latch is None or not callable(getattr(latch, 'wait_carriage', None)):
                raise gcmd.error('The AUX carriage latch check is unavailable.')
            self.verify_demo_carriage(None, latch)
        if seated:
            minimum_z = WIPE_BED_Z if gcmd.get_int('WIPE', 0, minval=0, maxval=1) else DOCK_BED_Z
            self.stage_bed(gcmd, toolhead, native, minimum_z=minimum_z)
            position = toolhead.get_position()
        if manual is not None or demo is not None:
            self.begin_manual_session()
        if demo is not None:
            self.demo_latch = latch
        self.test_aux_tool = None
        self.token, self.bed_z, self.lift = token, position[2], 'UP'
        self.safe_y, self.seated = safe, seated

    def set_lift(self, gcmd, y):
        dock = gcmd.get_int('DOCK', minval=2, maxval=3)
        position = gcmd.get('POSITION')
        if dock not in self.seated or self.staged_dock != dock:
            raise gcmd.error(f'Stage for Dock {dock} before moving its lift.')
        if y > self.clear_y + 1e-6:
            raise gcmd.error(f'Dock {dock} lift requires a taught dock and idle carriage at or forward of Y{self.clear_y:g}')
        if position == 'MOVING' and (self.lift == 'UP' or (self.lift == 'DOWN' and dock == self.active_dock)):
            if self.manual_transfer is not None:
                raise gcmd.error('Confirm the physical AUX transfer before raising the rack.')
            self.next_lift = 'DOWN' if self.lift == 'UP' else 'UP'
            self.active_dock, self.lift = dock, 'MOVING'
        elif self.lift == 'MOVING' and dock == self.active_dock and position == self.next_lift:
            self.lift, self.next_lift = position, None
            if position == 'UP':
                self.active_dock = None
        else:
            raise gcmd.error('Only the active dock can complete its lift. Raise it before using the other dock')

    def cold_wipe(self, gcmd, toolhead, native, tools, attached):
        tool = gcmd.get_int('TOOL', minval=5, maxval=12)
        dock = tool_dock(tool)
        if self.lift != 'DOWN' or self.active_dock != dock or attached is not None or self.test_aux_tool != tool:
            raise gcmd.error(f'Dock {dock} must be DOWN with T{tool} picked and stock tools parked.')
        if not self.bed_clear(native, toolhead.get_position()[2], minimum_z=WIPE_BED_Z):
            raise gcmd.error('Verify machine Z7 clearance before cleaning an AUX tool.')

        if self.calibration is not None:
            self.calibration.heat_is_ready(tool)
        stock = tools[(tool - 1) % len(STOCK_NAMES)][0]
        direction = 1 if stock.grab_dir else -1
        seat_x = gcmd.get_float('X')
        seat_y = self.seated[dock]
        pickup_x = seat_x + direction * (stock.horizontal_move_x - stock.retract_x_dist)
        try:
            paths = cold_wipe_paths(seat_x, seat_y, self.clear_y, direction, pickup_x)
        except ValueError as exc:
            raise gcmd.error(str(exc)) from None
        step = gcmd.get('STEP')
        if step not in paths:
            raise gcmd.error('Use a defined cold wipe step.')
        start, moves = paths[step]
        current = toolhead.get_position()[:2]
        if any(abs(value - expected) > .001 for value, expected in zip(current, start)):
            raise gcmd.error('Carriage is off the verified pickup lane or wipe approach.')

        # Check the entire wipe before entering the rod. Check each leg again
        # against the current position and native machine limits before moving.
        checked = [move for _, leg in paths.values() for move in leg] if step == 'CUTOFF_APPROACH' else moves
        rear_limit = seat_y - WIPE_MARGIN_Y
        if current[1] > rear_limit or any(y > rear_limit for _, y, _ in checked):
            raise gcmd.error(f'Cold wipe is limited to machine Y{rear_limit:.3f}.')
        self.verify_path(gcmd, toolhead, native, checked)

        # The last BRUSH waypoint withdraws from the brush entry to safe Y.
        groups = ((WIPE_MAX_ACCEL, moves),)
        if step == 'BRUSH':
            groups = ((WIPE_BRUSH_ACCEL, moves[:-1]), (WIPE_MAX_ACCEL, moves[-1:]))
        _, accel = toolhead.get_max_velocity()
        try:
            for accel_limit, group in groups:
                toolhead.set_accel(min(accel, accel_limit))
                for x, y, speed in group:
                    toolhead.manual_move([x, y], speed)
            toolhead.wait_moves()
        finally:
            toolhead.set_accel(accel)
        if any(abs(value - expected) > .001 for value, expected in zip(toolhead.get_position()[:2], moves[-1])):
            raise gcmd.error('Cold wipe did not finish at its commanded XY.')

    def cross_stage(self, gcmd, toolhead, native, tools, attached):
        source = gcmd.get_int('TOOL', minval=5, maxval=12)
        target = gcmd.get_int('TARGET', minval=5, maxval=12)
        percent = gcmd.get_int('PERCENT')
        bank = tool_dock(source)
        if (self.cross is not None or self.lift != 'UP' or self.active_dock is not None
                or attached is not None or self.test_aux_tool != source
                or set(self.seated) != {2, 3} or bank == tool_dock(target) or percent not in PERCENTS):
            raise gcmd.error('Start the cross-dock swap with both docks UP and the source tool attached.')
        if bank == 3 and self.seated[3] > self.seated[2]:
            raise gcmd.error('Dock 3 Pick Y must be at or forward of Dock 2 Pick Y for the both-down return.')
        common_y = min(CROSS_FRONT_Y, self.safe_y[2], self.safe_y[3])
        if common_y < native['axis_minimum'][1]:
            raise gcmd.error('The shared dock clearance is outside machine Y travel.')
        initial_y = common_y if bank == 3 else self.safe_y[2]
        stock = tools[(source - 1) % len(STOCK_NAMES)][0]
        self.move_forward(gcmd, toolhead, native, stock, initial_y, percent)
        self.staged_dock = bank
        self.cross = {'source': source, 'target': target, 'step': 'LOWER', 'moving': False,
                      'common_y': common_y, 'positions': {2: 'UP', 3: 'UP'}}

    def cross_clearance(self):
        step = self.cross['step']
        if step == 'LOWER' and tool_dock(self.cross['source']) == 2:
            return self.safe_y[2]
        if step == 'RAISE':
            return self.safe_y[tool_dock(self.cross['target'])]
        return self.cross['common_y']

    def cross_lift(self, gcmd, y, attached):
        step, phase = gcmd.get('STEP'), gcmd.get('PHASE')
        cross = self.cross
        if cross is None or step != cross['step'] or attached is not None:
            raise gcmd.error('The cross-dock lift sequence changed.')
        clearance = self.cross_clearance()
        if y > clearance + 1e-6:
            raise gcmd.error(f'Cross-dock lift requires a stationary carriage at or forward of Y{clearance:g}.')
        source, target = cross['source'], cross['target']
        source_bank, target_bank = tool_dock(source), tool_dock(target)
        expected_tool = {'LOWER': source, 'TRANSFER': None, 'RAISE': target}[step]
        if self.test_aux_tool != expected_tool:
            raise gcmd.error('Tool attachment disagrees with the cross-dock lift sequence.')
        destinations = CROSS_LIFTS[source_bank][step]
        if phase == 'BEGIN' and not cross['moving']:
            if any(cross['positions'][bank] == endpoint for bank, endpoint in destinations.items()):
                raise gcmd.error('A dock is already at its requested cross-dock endpoint.')
            cross['positions'].update(dict.fromkeys(destinations, 'MOVING'))
            cross['moving'] = True
            self.lift = 'MOVING'
            return
        if phase != 'COMPLETE' or not cross['moving']:
            raise gcmd.error('The cross-dock lift has not started.')
        cross['positions'].update(destinations)
        cross['moving'] = False
        if step == 'RAISE':
            self.cross, self.active_dock, self.lift = None, None, 'UP'
            return
        bank = source_bank if step == 'LOWER' else target_bank
        cross['step'] = 'TRANSFER' if step == 'LOWER' else 'RAISE'
        self.staged_dock, self.active_dock, self.lift = bank, bank, 'DOWN'

    def run(self, gcmd):
        action = gcmd.get('ACTION')
        params = {
            'ARM': {'TOKEN', 'CLEAR', 'DOCKS', 'D2_CLEAR', 'D2_SEAT', 'D3_CLEAR', 'D3_SEAT'},
            'STAGE': {'TOKEN', 'TOOL', 'PERCENT'},
            'LIFT': {'TOKEN', 'DOCK', 'POSITION'},
            'AUX': {'TOKEN', 'TOOL', 'PATH', 'X', 'PERCENT'},
            'WIPE': {'TOKEN', 'TOOL', 'X', 'STEP'},
            'WRAP_SWEEP': {'TOKEN', 'TOOL', 'PERCENT'},
            'STOCK': {'TOKEN', 'TOOL', 'PATH', 'PERCENT'},
            'CROSS_STAGE': {'TOKEN', 'TOOL', 'TARGET', 'PERCENT'},
            'CROSS_LIFT': {'TOKEN', 'STEP', 'PHASE'},
            'END': {'TOKEN'}, 'RELEASE': {'CLEAR'}, 'HOME_XY': {'CLEAR'},
            'MANUAL_CONFIRM': {'TOKEN', 'PATH', 'TOOL'},
            'MANUAL_HOLD': {'TOKEN', 'TOOL'}, 'MANUAL_RESUME': {'TOKEN', 'TOOL'},
            'MANUAL_ABORT': {'TOKEN'}, 'MANUAL_RECOVER': {'CLEAR'},
        }
        supplied = set(gcmd.get_command_parameters())
        if action == 'ARM':
            params['ARM'].update(supplied & {'WIPE', 'MANUAL', 'LATCH_DEMO'})
            if 'CALIBRATE' in supplied:
                params['ARM'].update({'CALIBRATE', 'TEMP'})
            if 'SERVICE' in supplied:
                params['ARM'].update({'SERVICE', 'TOOL', 'TEMP', 'MATERIAL'})
        params['FILAMENT_PRESENT'] = params['FILAMENT_HEAT'] = {'TOKEN', 'TOOL'}
        params['FILAMENT_FEED'] = {'TOKEN', 'TOOL', 'STEP'}
        params['FILAMENT_STAGE_WIPE'] = {'TOKEN', 'TOOL', 'X'}
        params['FILAMENT_FINISH'] = {'TOKEN'}
        for operation in ('CAL_PRESENT', 'CAL_PLATE', 'CAL_SAMPLE'):
            params[operation] = {'TOKEN', 'TOOL'}
        params['CAL_STOCK'] = {'TOKEN', 'TOOL', 'OPERATION'}
        params['CAL_AUX_TEMP'] = {'TOKEN', 'TOOL', 'MODE'}
        params['CAL_FINISH'] = {'TOKEN'}
        if action not in params or supplied != params[action] | {'ACTION'}:
            raise gcmd.error('Unexpected toolchange test parameters')
        if self.print_demo.armed:
            raise gcmd.error('The attended print owns the carriage and racks.')
        if action == 'MANUAL_RECOVER':
            if self.manual_state == 'idle' or gcmd.get_int('CLEAR') != 1:
                raise gcmd.error('Confirm the AUX heads are parked and both rack paths are clear.')
            self.manual.inspect(self.reactor.monotonic(), allow_settling=True)
            self.require_heaters_off(gcmd)
            self.finish_manual_session()
            self.test_aux_tool = None
            self.reset()
            return
        if action == 'MANUAL_ABORT':
            if self.manual_state not in ('active', 'holding', 'recovery') or gcmd.get('TOKEN') != self.token:
                raise gcmd.error('The manual exchange session changed.')
            self.manual_state = 'recovery'
            return
        if self.manual_state == 'recovery':
            raise gcmd.error('Verify the AUX carriage is clear before manual tool recovery.')
        if action == 'RELEASE':
            if self.manual_state != 'idle':
                raise gcmd.error('Park the AUX head or use manual tool recovery before clearing the interlock.')
            if gcmd.get_int('CLEAR') != 1:
                raise gcmd.error('Inspect the carriage and dock before releasing the test lock')
            self.reset()
            return
        if action == 'HOME_XY':
            if self.token is not None or gcmd.get_int('CLEAR') != 1:
                raise gcmd.error('Release the test lock and confirm the homing path is clear')
            toolhead, native, _, _ = self.ready(gcmd, require_xy=False)
            if (not set('xy').issubset(native['homed_axes']) or (
                    'z' not in native['homed_axes'] and not self.bed_clear(native, toolhead.get_position()[2]))):
                if not callable(self.gcode.ready_gcode_handlers.get(HOME_XY)):
                    raise gcmd.error('Home XY Only is unavailable on this printer')
                self.gcode.run_script_from_command(HOME_XY + ' FRONT_CLEAR=1')
            return
        token = gcmd.get('TOKEN')
        if not re.fullmatch('[0-9a-f]{32}', token):
            raise gcmd.error('Invalid toolchange test session')
        service_start = action == 'ARM' and 'SERVICE' in supplied
        if service_start:
            self.select_stock_for_filament(gcmd)
        initial_calibration = action == 'ARM' and 'CALIBRATE' in supplied
        toolhead, native, tools, attached = self.ready(
            gcmd, require_xy=not (initial_calibration or service_start))
        y = toolhead.get_position()[1]
        if action == 'ARM':
            self.arm(gcmd, token, toolhead, native, tools)
            return
        if self.token != token:
            raise gcmd.error('Toolchange test session changed')
        if self.calibration is not None and set(native['homed_axes']) != set('xyz'):
            raise gcmd.error('Calibration lost its XYZ position reference.')
        if self.calibration is not None and action in ('WRAP_SWEEP', 'CROSS_STAGE', 'CROSS_LIFT'):
            raise gcmd.error('Calibration requires a single moving dock.')
        if action in ('LIFT', 'CROSS_LIFT') and not self.bed_clear(native, toolhead.get_position()[2]):
            raise gcmd.error('Verify the bed is at or below machine Z6 before moving an AUX dock.')
        if self.cross is not None and action not in ('CROSS_LIFT', 'AUX'):
            raise gcmd.error('Finish the cross-dock exchange before starting another leg.')
        if self.manual_state == 'holding' and action != 'MANUAL_RESUME':
            raise gcmd.error('Use the Toolheads screen to park or swap the mounted AUX head.')
        if self.manual_state == 'active':
            allowed = {'STAGE', 'STOCK', 'LIFT', 'AUX', 'END', 'MANUAL_CONFIRM', 'MANUAL_HOLD'}
            if self.demo_latch is not None:
                allowed = {'STAGE', 'STOCK', 'LIFT', 'AUX', 'END', 'WRAP_SWEEP'}
            if action not in allowed:
                raise gcmd.error('Finish the current attended exchange first.')
        if action in ('MANUAL_HOLD', 'MANUAL_RESUME'):
            expected = 'active' if action == 'MANUAL_HOLD' else 'holding'
            tool = gcmd.get_int('TOOL', minval=5, maxval=12)
            if (self.manual_state != expected or self.test_aux_tool != tool or self.manual_transfer is not None
                    or attached is not None or self.lift != 'UP' or self.active_dock is not None
                    or self.clear_y is None or y > self.clear_y + 1e-6):
                raise gcmd.error('Could not verify the mounted AUX head and carriage clearance.')
            self.manual_state = 'holding' if action == 'MANUAL_HOLD' else 'active'
            if action == 'MANUAL_HOLD':
                self.check_print_frame(tool, toolhead)
            else:
                self.print_frame = None
            return
        if action == 'MANUAL_CONFIRM':
            transfer = (gcmd.get('PATH'), gcmd.get_int('TOOL', minval=5, maxval=12))
            if (self.manual_state != 'active' or self.manual_transfer != transfer or self.lift != 'DOWN'
                    or self.active_dock != tool_dock(transfer[1]) or attached is not None
                    or self.clear_y is None or y > self.clear_y + 1e-6):
                raise gcmd.error('The manual AUX transfer confirmation changed.')
            self.manual_transfer = None
            return
        if action == 'CROSS_LIFT':
            self.cross_lift(gcmd, y, attached)
            return
        if action == 'LIFT':
            if attached is not None:
                raise gcmd.error('Park the stock tool before moving an AUX dock.')
            self.set_lift(gcmd, y)
            return
        if action == 'END':
            if self.lift != 'UP' or self.clear_y is None or y > self.clear_y + 1e-6:
                raise gcmd.error('Finish with both docks UP and the carriage in its verified staging area.')
            if self.manual_state == 'active':
                if self.test_aux_tool is not None or self.manual_transfer is not None:
                    raise gcmd.error('Park the AUX head before ending manual tool control.')
                self.finish_manual_session()
            self.reset()
            return
        self.internal = True
        try:
            if action.startswith('FILAMENT_'):
                if not isinstance(self.calibration, AuxFilamentService):
                    raise gcmd.error('Arm an AUX filament service session first.')
                self.calibration.filament_action(action, gcmd, toolhead, native, tools, attached)
            elif action.startswith('CAL_'):
                if self.calibration is None or isinstance(self.calibration, AuxFilamentService):
                    raise gcmd.error('Arm an offset calibration session first.')
                self.calibration.action(action, gcmd, toolhead, native, tools, attached)
            elif action == 'STAGE':
                self.stage(gcmd, toolhead, native, tools)
            elif action == 'CROSS_STAGE':
                self.cross_stage(gcmd, toolhead, native, tools, attached)
            elif action == 'STOCK':
                if (self.lift != 'UP' or self.staged_dock != 1 or y > self.clear_y + 1e-6
                        or self.test_aux_tool is not None):
                    raise gcmd.error('Stage at the stock approach with both docks UP before a stock toolchange.')
                tool = gcmd.get_int('TOOL', minval=1, maxval=4)
                self.stock_move(gcmd, toolhead, native, tools[tool - 1][0], STOCK_NAMES[tool - 1], attached, tool)
            elif action == 'AUX':
                tool = gcmd.get_int('TOOL', minval=5, maxval=12)
                dock = tool_dock(tool)
                if (self.lift != 'DOWN' or dock != self.active_dock or attached is not None
                        or self.manual_transfer is not None):
                    raise gcmd.error(f'Dock {dock} must be DOWN with all stock tools parked')
                path = gcmd.get('PATH')
                if ((path == 'PICK' and self.test_aux_tool is not None)
                        or (path == 'PLACE' and self.test_aux_tool != tool)):
                    raise gcmd.error('AUX attachment disagrees with the requested toolchange.')
                withdraw_y = None
                if self.cross is not None:
                    expected = ('PLACE', self.cross['source']) if self.cross['step'] == 'TRANSFER' else (
                        'PICK', self.cross['target'])
                    if (path, tool) != expected:
                        raise gcmd.error('Use the selected source and target in the cross-dock exchange order.')
                    if path == 'PLACE':
                        withdraw_y = self.cross['common_y']
                if self.demo_latch is not None:
                    self.verify_demo_carriage(tool if path == 'PLACE' else None)
                self.aux_move(gcmd, toolhead, native, tools[(tool - 1) % len(STOCK_NAMES)][0], withdraw_y)
                if self.demo_latch is not None:
                    self.verify_demo_carriage(tool if path == 'PICK' else None)
                self.test_aux_tool = tool if path == 'PICK' else None
                if self.manual_state == 'active' and self.demo_latch is None:
                    self.manual_transfer = path, tool
            elif action == 'WIPE':
                self.cold_wipe(gcmd, toolhead, native, tools, attached)
            elif action == 'WRAP_SWEEP':
                self.wrap_sweep(gcmd, toolhead, native, tools, attached)
        finally:
            self.internal = False
        if action.startswith(('CAL_', 'FILAMENT_')):
            self.calibration.wait_for_motion_queue(action)
