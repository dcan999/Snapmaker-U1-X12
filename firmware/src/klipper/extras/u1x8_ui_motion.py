"""Bounded manual U1X8 moves, dispatched through the existing G1 handler.

Additive Klipper extra; no stock handler, mode, heater or interlock is replaced.
Only stock physical tools 0..3 have verified attachment sensors at this stage.
"""
import math

VERSION = 'u1x8-manual-motion-v0.8.0'
NAMES = ('extruder', 'extruder1', 'extruder2', 'extruder3')
DISTANCES = (0.1, 1., 10., 100.)
E_DISTANCES = (1., 10., 50.)
E_SPEEDS = (1., 5., 10.)
DIRECTIONS = ('X-', 'X+', 'Y-', 'Y+', 'Z-', 'Z+')
JOG_SPEED = 30.  # physical mm/s, capped again by current native velocity limits
Z_JOG_SPEED = 10.


class Refused(ValueError):
    pass


def finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise Refused('Movement status is incomplete or non-finite')
    return float(value)


class U1X8UIMotion:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.busy = False
        self.xy_bed_clear_z = None
        self.printer.register_event_handler('stepper_enable:motor_off', self.forget_xy_bed_clearance)
        self.gcode.register_command('UX_UI_JOG', self.cmd_JOG,
                                   desc='Bounded U1X8 manual XY step')
        self.gcode.register_command('UX_UI_RELEASE_XY', self.cmd_RELEASE_XY,
                                    desc='Release carriage X/Y for manual alignment')
        self.gcode.register_command('UX_UI_HOME_XY_ONLY', self.cmd_HOME_XY_ONLY,
                                    desc='Verified XY-only front homing')
        self.gcode.register_command('UX_UI_EXTRUDE', self.cmd_EXTRUDE,
                                   desc='U1X8 attached hot stock tool extrusion')

    def status(self, name, eventtime):
        value = self.printer.lookup_object(name).get_status(eventtime)
        if not isinstance(value, dict):
            raise Refused('Missing ' + name + ' status')
        return value

    def forget_xy_bed_clearance(self, *_args):
        self.xy_bed_clear_z = None

    def inspect(self, eventtime, *, allow_settling=False, allow_calibration=False):
        if self.printer.get_state_message()[1] != 'ready':
            raise Refused('Klipper is not ready')
        if self.busy:
            raise Refused('Wait for the current manual move to finish')
        ps = self.status('print_stats', eventtime)
        if (ps['state'] not in ('standby', 'complete', 'cancelled', 'error')
            or self.status('pause_resume', eventtime)['is_paused'] is not False
            or self.status('virtual_sdcard', eventtime)['is_active'] is not False):
            raise Refused('Manual movement is locked during printing or a paused job')
        msm = self.status('machine_state_manager', eventtime)
        if any(isinstance(msm[k], bool) or not isinstance(msm[k], int) for k in ('main_state', 'action_code')):
            raise Refused('Unrecognized native machine state')
        oem_calibration = (allow_calibration and msm['main_state'] == 2
                           and msm['action_code'] in (0, 192, 193, 194, 195))
        if not oem_calibration and (msm['main_state'] != 0 or msm['action_code'] != 0):
            raise Refused('Wait for the current printer operation to finish')
        idle_state = self.status('idle_timeout', eventtime)['state']
        if idle_state not in ('Idle', 'Ready') and not (allow_settling and idle_state == 'Printing'):
            raise Refused('Wait for printer movement to finish')
        toolhead = self.printer.lookup_object('toolhead')
        native = toolhead.get_status(eventtime)
        if native['extruder'] not in NAMES:
            raise Refused('Auxiliary attachment and movement are not integrated yet')
        print_time, estimated, empty = toolhead.check_busy(eventtime)
        if not empty or finite(print_time) > finite(estimated):
            raise Refused('Wait for queued printer movement to finish')
        active = []
        tools = []
        for i, name in enumerate(NAMES):
            obj = self.printer.lookup_object(name)
            value = obj.get_status(eventtime)
            pins = tuple(value[k] for k in ('park_pin', 'active_pin', 'grab_valid_pin'))
            if any(type(pin) is not bool for pin in pins) or type(value['activating_move']) is not bool:
                raise Refused('Native tool sensor values are unavailable')
            if value['activating_move']:
                raise Refused('Wait for the tool change to finish')
            if value['state'] == 'ACTIVATE' and pins == (False, True, True):
                active.append(i)
            elif value['state'] != 'PARKED' or pins != (True, False, False):
                raise Refused('Tool attachment is unknown; inspect carriage and docks')
            tools.append((obj, value))
        if len(active) > 1:
            raise Refused('Conflicting attached tool sensors')
        attached = active[0] if active else None
        expected = [NAMES[attached], 0] if attached is not None else [native['extruder'], 1]
        if attached is not None and native['extruder'] != NAMES[attached]:
            raise Refused('Selected native tool and physical attachment disagree')
        for obj, value in tools:
            aggregate = value['real_extruder_stats']
            if (not isinstance(aggregate, list) or len(aggregate) != 2
                or type(aggregate[1]) is not int or aggregate != expected):
                raise Refused('Native tool attachment summaries disagree')
        gm = self.printer.lookup_object('gcode_move')
        for value in (*gm.last_position, *gm.base_position, gm.speed, gm.speed_factor, gm.extrude_factor):
            finite(value)
        if gm.speed_factor <= 0 or gm.extrude_factor <= 0:
            raise Refused('Speed/flow override must be greater than zero')
        if type(gm.absolute_coord) is not bool or type(gm.absolute_extrude) is not bool:
            raise Refused('Unrecognized coordinate modes')
        return toolhead, native, tools, attached, gm

    def jog_limits(self, toolhead, native, tools):
        if getattr(toolhead.get_kinematics(), 'ignore_check_move_limit', None) is not False:
            raise Refused('Native travel-limit checks must be enabled')
        if not isinstance(native['homed_axes'], str) or not all(a in native['homed_axes'] for a in 'xy'):
            raise Refused('Home XY before jogging; arrows never home automatically')
        low, high = native['axis_minimum'], native['axis_maximum']
        xmin, ymin, xmax, ymax = map(finite, (low[0], low[1], high[0], high[1]))
        # Use calibrated runtime dock data, including extruder_config.json
        # adjustments. Do not expose the rear docking approach to manual arrows.
        for obj, _ in tools:
            idle = finite(obj.y_idle_position)
            park = finite(obj.xy_park_position[1])
            if not ymin < idle < park <= ymax:
                raise Refused('Native dock approach geometry needs review')
        idle_y = min(finite(obj.y_idle_position) for obj, _ in tools)
        if self.printer.lookup_object('u1x8_adock_y_guard', None) is None:
            # Dock 2 teaching needs up to 10 mm beyond the stock idle line.
            extended_y = min(idle_y + 10.0, 260.0)
            if extended_y < min(finite(obj.xy_park_position[1]) for obj, _ in tools):
                idle_y = extended_y
        ymax = min(ymax, idle_y)
        if not xmin < xmax or not ymin < ymax:
            raise Refused('Invalid native manual travel limits')
        return [xmin, ymin, xmax, ymax]

    def check_jog(self, toolhead, native, tools, gm, direction, distance):
        if direction.startswith('Z'):
            if 'z' not in native['homed_axes']:
                raise Refused('Home Z before jogging the bed')
            if toolhead.get_kinematics().ignore_check_move_limit is not False:
                raise Refused('Native travel-limit checks must be enabled')
            low, high = finite(native['axis_minimum'][2]), finite(native['axis_maximum'][2])
            current = finite(toolhead.get_position()[2])
            target = current + (distance if direction == 'Z+' else -distance)
            if not (low <= current <= high and low <= target <= high):
                raise Refused('Selected Z step crosses a native bed limit')
            return 'Z', target
        bounds = self.jog_limits(toolhead, native, tools)
        actual = [finite(x) for x in toolhead.get_position()[:2]]
        # Ordinary bed mesh may change Z, but an XY-transform needs an explicit
        # geometry review before the dock cap can be expressed in this space.
        if any(abs(actual[i] - gm.last_position[i]) > 0.000001 for i in (0, 1)):
            raise Refused('XY transform needs review before manual jogging')
        for i in (0, 1):
            if not bounds[i] <= actual[i] <= bounds[i+2]:
                raise Refused('Carriage is outside the manual jog area; use native recovery')
        axis = 0 if direction[0] == 'X' else 1
        delta = distance if direction[1] == '+' else -distance
        target = actual[axis] + delta
        if not bounds[axis] <= target <= bounds[axis+2]:
            raise Refused('Selected step crosses the travel limit or stock dock approach')
        value = (gm.last_position[axis] - gm.base_position[axis] + delta
                 if gm.absolute_coord else delta)
        return direction[0], value

    def check_extrude(self, tools, attached, tool_id, distance, speed):
        if tool_id != attached:
            raise Refused('Select the physically attached tool before extruding')
        obj, value = tools[tool_id]
        heater = obj.get_heater()
        if value['can_extrude'] is not True or heater.can_extrude is not True:
            raise Refused('Heat the attached tool above its configured minimum before extrusion/retraction')
        if abs(distance) > finite(obj.max_e_dist) or speed > finite(obj.max_e_velocity):
            raise Refused('Selected extrusion distance/speed exceeds native limits')

    def get_status(self, eventtime):
        result = {'version': VERSION, 'busy': self.busy, 'attached_id': None,
            'xy_release_revision': 2,
            'jog_allowed': {str(d): {k: False for k in DIRECTIONS} for d in DISTANCES},
            'extrude_allowed': [False]*8, 'jog_reason': 'Movement unavailable',
            'extrude_reason': 'Extrusion unavailable', 'position': None, 'jog_limits': None,
            'z_homed': False, 'z_jog_reason': 'Bed movement unavailable'}
        try:
            toolhead, native, tools, attached, gm = self.inspect(eventtime)
            result['attached_id'] = attached
            result['position'] = list(map(finite, toolhead.get_position()[:3]))
            result['z_homed'] = 'z' in native['homed_axes']
            result['z_jog_reason'] = ('10 mm/s within native Z limits' if result['z_homed']
                                      else 'Home Z before jogging the bed')
            for distance in DISTANCES:
                for direction in ('Z-', 'Z+'):
                    try:
                        self.check_jog(toolhead, native, tools, gm, direction, distance)
                        result['jog_allowed'][str(distance)][direction] = True
                    except Refused:
                        pass
            try:
                result['jog_limits'] = self.jog_limits(toolhead, native, tools)
                for distance in DISTANCES:
                    for direction in ('X-', 'X+', 'Y-', 'Y+'):
                        try:
                            self.check_jog(toolhead, native, tools, gm, direction, distance)
                            result['jog_allowed'][str(distance)][direction] = True
                        except Refused:
                            pass
                result['jog_reason'] = '30 mm/s; stops at native limits and the stock dock approach'
            except Refused as exc:
                result['jog_reason'] = str(exc)
            if attached is None:
                raise Refused('Attach a stock tool before extrusion/retraction')
            self.check_extrude(tools, attached, attached, 50., 10.)
            result['extrude_allowed'][attached] = True
            result['extrude_reason'] = 'Selected tool must match the attached hot tool'
        except (Refused, KeyError, TypeError, AttributeError, IndexError) as exc:
            reason = str(exc) if isinstance(exc, Refused) else 'Printer movement status is incomplete'
            if result['position'] is None:
                result['jog_reason'] = reason
                result['z_jog_reason'] = reason
            result['extrude_reason'] = reason
        return result

    def parameters(self, gcmd, expected):
        params = gcmd.get_command_parameters()
        if set(params) != set(expected):
            raise Refused('Expected only ' + ', '.join(expected))
        return params

    def perform(self, gm, axis, value, speed):
        old_speed = gm.speed
        self.busy = True
        try:
            # No G90/G91/M82/M83/G92/SAVE/RESTORE, no tool activation or heat.
            # Current handler is resolved at dispatch time, preserving wrappers.
            self.gcode.run_script_from_command('G1 %s%.12f F%.12f' %
                (axis, value, speed / gm.speed_factor))
            self.printer.lookup_object('toolhead').wait_moves()
        finally:
            gm.speed = old_speed
            self.busy = False

    def cmd_JOG(self, gcmd):
        try:
            params = self.parameters(gcmd, ('DIRECTION', 'DISTANCE'))
            direction, distance = params['DIRECTION'], float(params['DISTANCE'])
            if direction not in DIRECTIONS or distance not in DISTANCES:
                raise Refused('Unsupported jog direction/distance')
            toolhead, native, tools, _, gm = self.inspect(self.reactor.monotonic())
            axis, value = self.check_jog(toolhead, native, tools, gm, direction, distance)
            if axis == 'Z':
                self.busy = True
                try:
                    toolhead.manual_move([None, None, value], Z_JOG_SPEED)
                    toolhead.wait_moves()
                finally:
                    self.busy = False
            else:
                self.perform(gm, axis, value, min(JOG_SPEED, finite(native['max_velocity'])))
        except (Refused, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            raise gcmd.error(str(exc))

    CARRIAGE_AXES = ('stepper_x', 'stepper_y')
    BED_CLEARANCE_MM = 30.0
    REVIEWED_HOMING = (
        '5f00f1d3ced93473239dadc909ea554a1ba036f5ecb0dafca8ea7ae8efff9626',
        '882e6f5a062e28642383b58b747735e2708cf4809f3684233408f0db8492166a',
    )

    @staticmethod
    def _release_tmc_helper(name, tracking):
        from .tmc import TMCCommandHelper

        for callback in tracking.callbacks:
            helper = getattr(callback, '__self__', None)
            if (isinstance(helper, TMCCommandHelper) and helper.stepper_name == name
                    and callback == helper._handle_stepper_enable
                    and type(helper.toff) is int and helper.toff > 0
                    and helper.fields.lookup_register('toff') == 'CHOPCONF'):
                return helper
        raise Refused(f'{name} has no verified TMC callback for its shared enable line')

    @staticmethod
    def _release_toff(helper):
        raw = helper.mcu_tmc.get_register('CHOPCONF')
        return helper.fields.get_field('toff', raw)

    @staticmethod
    def _check_release_pin_counts(groups, enabled):
        for pin, names in groups.items():
            count = sum(enabled[name] for name in names)
            if pin.enable_count != count:
                raise Refused('Shared enable reference count disagrees with motor state')

    def cmd_RELEASE_XY(self, gcmd):
        if gcmd.get_command_parameters():
            raise gcmd.error('UX_UI_RELEASE_XY takes no parameters')
        try:
            toolhead, native, _, _, _ = self.inspect(self.reactor.monotonic())
            dock_test = self.printer.lookup_object('u1x12_dock2_test', None)
            if dock_test is not None and dock_test.token is not None:
                raise Refused('Release the Dock 2 Toolchange Test lock in Recovery first')
            kin = toolhead.get_kinematics()
            if not all(callable(getattr(kin, name, None)) for name in ('note_x_not_homed', 'note_y_not_homed')):
                raise Refused('Native U1 XY reference invalidation is unavailable')
            stepper_enable = self.printer.lookup_object('stepper_enable')
            enables = stepper_enable.enable_lines
            groups = {stepper_enable.lookup_enable(name).enable: [] for name in self.CARRIAGE_AXES}
            if any(pin.mcu_enable is None for pin in groups):
                raise Refused('X/Y enable hardware is unavailable')
            for name, tracking in enables.items():
                if tracking.enable in groups:
                    groups[tracking.enable].append(name)
            soft = {}
            for pin, names in groups.items():
                if len(names) > 1 or not pin.is_dedicated:
                    for name in names:
                        soft[name] = self._release_tmc_helper(name, enables[name])

            self.busy = True
            try:
                toolhead.wait_moves()
                before = {name: tracking.is_motor_enabled() for name, tracking in enables.items()}
                self._check_release_pin_counts(groups, before)
                toff = {name: self._release_toff(helper) for name, helper in soft.items()}
                for name, value in toff.items():
                    if bool(value) != before[name]:
                        raise Refused(f'{name} driver output disagrees with native enable tracking')

                guard = self.printer.lookup_object('u1x8_adock_y_guard', None)
                if guard is not None:
                    guard._lock()
                kin.note_x_not_homed()
                kin.note_y_not_homed()
                homed = toolhead.get_status(self.reactor.monotonic())['homed_axes']
                if (set(homed) & set('xy')) or ('z' in homed) != ('z' in native['homed_axes']):
                    raise Refused('Could not invalidate only the XY reference')

                # Native per-stepper disable calls the TMC callback and keeps the
                # physical shared enable on while any other driver still owns it.
                for name in self.CARRIAGE_AXES:
                    stepper_enable.motor_debug_enable(name, 0)
                toolhead.wait_moves()
                after = {name: tracking.is_motor_enabled() for name, tracking in enables.items()}
                for name, enabled in after.items():
                    expected = False if name in self.CARRIAGE_AXES else before[name]
                    if enabled != expected:
                        raise Refused(f'{name} native enable state did not verify after X/Y release')
                self._check_release_pin_counts(groups, after)
                for name, helper in soft.items():
                    expected_toff = 0 if name in self.CARRIAGE_AXES else toff[name]
                    if self._release_toff(helper) != expected_toff:
                        raise Refused(f'{name} TMC output did not verify after X/Y release')
            finally:
                self.busy = False
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            raise gcmd.error(str(exc)) from None
        gcmd.respond_info('Carriage X/Y released. Home XY Only before powered jogging.')


    def lower_bed_for_xy(self, toolhead, native, kin, override):
        rail = kin.rails[2]
        low, high = map(finite, rail.get_range())
        z_home = rail.get_homing_info()
        settings = self.status('configfile', self.reactor.monotonic())['settings']['stepper_z']
        if (z_home.positive_dir is not True or z_home.position_endstop != high
                or settings.get('endstop_pin') != 'tmc2209_stepper_z:virtual_endstop'
                or not 0 < finite(z_home.speed) <= 10):
            raise Refused('The Z rail does not match the reviewed downward U1 clearance move')
        distance = self.BED_CLEARANCE_MM
        if 'z' in native['homed_axes']:
            start = finite(toolhead.get_position()[2])
            if not low <= start <= high - distance:
                raise Refused('Less than 30 mm of downward bed travel remains')
            toolhead.manual_move([None, None, start + distance], 10.0)
        else:
            from hashlib import sha256
            from pathlib import Path
            from . import homing

            if (sha256(Path(homing.__file__).read_bytes()).hexdigest() not in self.REVIEWED_HOMING
                    or len(rail.get_endstops()) != 1):
                raise Refused('Could not verify the native sensorless Z clearance move')
            # The U1's positive-direction Z hop watches the lower stall endstop
            # and measures the shortened move if it trips. It leaves Z unhomed.
            # One extra millimeter allows for the position quantization.
            distance += 1.0
            start = high - distance
            if start < low:
                raise Refused('The requested clearance exceeds the Z rail travel')
            previous_raised = override.z_raised
            override.z_raised = False
            try:
                override._z_hop_move(distance)
            except BaseException:
                override.z_raised = previous_raised
                raise
        toolhead.wait_moves()
        end = finite(toolhead.get_position()[2])
        if end - start < self.BED_CLEARANCE_MM - 1e-6:
            raise Refused('The bed stopped before moving down 30 mm. X/Y homing canceled.')
        return end

    def cmd_HOME_XY_ONLY(self, gcmd):
        if (set(gcmd.get_command_parameters()) != {'FRONT_CLEAR'}
                or gcmd.get_int('FRONT_CLEAR', 0) != 1):
            raise gcmd.error('Confirm a clear front homing path before Home XY Only')
        try:
            toolhead, native, _, attached, _ = self.inspect(self.reactor.monotonic())
            kin = toolhead.get_kinematics()
            if self.printer.lookup_object('u1x8_adock_y_guard', None) is not None:
                raise Refused('Select Stock Mode for the CAN dock clearance and XY home')
            from .u1x8_adock_y_guard import ADockYGuard

            # Reuse the front-homing validator without installing the fixed-dock
            # fixture wrappers on the commissioning printer.
            checker = ADockYGuard.__new__(ADockYGuard)
            checker.printer, checker.toolhead, checker.kin = self.printer, toolhead, kin
            checker.reactor, checker.rear_y = self.reactor, native['axis_maximum'][1]
            override = self.printer.lookup_object('homing_xyz_override')
            if self.gcode.ready_gcode_handlers.get('G28') != override.cmd_G28:
                raise Refused('The active G28 handler differs from the reviewed U1 handler')
            checker._verify_front_homing()
            if kin.ignore_check_move_limit is not False:
                raise Refused('Native travel-limit checks must be enabled')
            if not all(callable(getattr(kin, name, None)) for name in ('note_x_not_homed', 'note_y_not_homed')):
                raise Refused('Native U1 XY reference invalidation is unavailable')
            if override.in_script or override.is_homing:
                raise Refused('Wait for the current homing operation to finish')
            z_homed = 'z' in native['homed_axes']
            stock_tool = NAMES[attached] if attached is not None else None

            def reject_z_home(*args, **kwargs):
                raise Refused('Home XY Only blocked a Z hop or Z probe request')

            saved_hop = override.z_hop
            guarded = ('_z_hop_move', '_z_probe_pre_process', '_z_probe_homing_move')
            saved_handlers = {name: getattr(override, name) for name in guarded}
            self.busy = True
            try:
                self.xy_bed_clear_z = None
                bed_clear = self.lower_bed_for_xy(toolhead, native, kin, override)
                if checker._stock_state() != stock_tool:
                    raise Refused('Tool state changed during bed clearance')
                # Run the reviewed XY-only path after the separate downward move.
                override.z_hop = 0.0
                for name in guarded:
                    setattr(override, name, reject_z_home)
                self.gcode.run_script_from_command('G28 X Y')
                toolhead.wait_moves()
                axes = toolhead.get_status(self.reactor.monotonic())['homed_axes']
                if (not {'x', 'y'}.issubset(axes) or (('z' in axes) != z_homed)
                        or abs(toolhead.get_position()[2] - bed_clear) > 1e-6
                        or kin.ignore_check_move_limit is not False
                        or checker._stock_state() != stock_tool):
                    raise Refused('XY-only homing did not verify the expected axes, bed, and tool state')
                self.xy_bed_clear_z = bed_clear
            except BaseException:
                kin.note_x_not_homed()
                kin.note_y_not_homed()
                raise
            finally:
                override.z_hop = saved_hop
                for name, handler in saved_handlers.items():
                    setattr(override, name, handler)
                self.busy = False
        except (Refused, OSError, ImportError, KeyError, ValueError, TypeError, AttributeError, IndexError) as exc:
            raise gcmd.error(str(exc)) from None
        gcmd.respond_info('Bed lowered at least 30 mm. Front XY home complete.')

    def cmd_EXTRUDE(self, gcmd):
        try:
            params = self.parameters(gcmd, ('TOOL', 'DISTANCE', 'SPEED'))
            if params['TOOL'] not in ('0', '1', '2', '3'):
                raise Refused('Auxiliary extrusion is not integrated yet')
            tool_id, distance, speed = int(params['TOOL']), float(params['DISTANCE']), float(params['SPEED'])
            if abs(distance) not in E_DISTANCES or speed not in E_SPEEDS:
                raise Refused('Unsupported extrusion distance/speed')
            _, _, tools, attached, gm = self.inspect(self.reactor.monotonic())
            self.check_extrude(tools, attached, tool_id, distance, speed)
            value = distance / gm.extrude_factor
            if gm.absolute_coord and gm.absolute_extrude:
                value += (gm.last_position[3] - gm.base_position[3]) / gm.extrude_factor
            self.perform(gm, 'E', value, speed)
        except (Refused, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            raise gcmd.error(str(exc))


def load_config(config):
    from .u1x12_dock2_native import LiveDock2, OBJECT
    motion = U1X8UIMotion(config)
    motion.printer.add_object(OBJECT, LiveDock2(motion))
    return motion
