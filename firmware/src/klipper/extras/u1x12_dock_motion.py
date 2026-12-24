# Dock 2 actuator commissioning. This is not a qualified tool-pickup controller.
# SPDX-License-Identifier: GPL-3.0-or-later
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import re
import tempfile

VERSION = 'dock2-motion-v0.1.1'
REVISION = 'dock2-manual-bench-v0.1.3'
HOME_CLEARANCE = 20.
NAMES = ('pitb_m0', 'pitb_m1')
SIGNS = (1., -1.)  # Observed: LEFT positive UP; RIGHT negative UP.
NATIVE = {
    'manual_stepper': '81a39c1caae8f67878e6eb388910fb16ae47732e74b402b29d677219943a0bf5',
    'tmc': 'c6f5536c02b470e0facb3c1e0f00773d6378c594eab542d5e600f1c23b67c5bc',
    'tmc5160': '7ce655e1f00c66858b6b7ed29a48134a028e25e238972d56376b18bcdfb60f0d',
    'homing': '5f00f1d3ced93473239dadc909ea554a1ba036f5ecb0dafca8ea7ae8efff9626',
}
CORE_NATIVE = {
    'mcu': 'a56250ebfec235d3188f696526b260cc06aac6484c74597e4c5a7ccaf4ebfe71',
    'stepper': 'c86a01920b0ab9400350cf745194efdb1c7abebe1bb85387a21a925816cf790f',
    # Existing X12 ToolHead.move bench guard; native timing methods unchanged.
    'toolhead': '89ecae76951fdfe3aa7dcfdf0e1ca3fa5f0b5c00f3bf9ec6281900ec2b87956d',
}
ACTIONS = ('enable', 'jog', 'home_up', 'go_down', 'set_down', 'set_up', 'disable', 'bench_jog', 'bench_set_down', 'bench_up', 'bench_down', 'release_xy')
DISTANCES = (.1, 1., 5., 10., 50.)
SPEEDS = (1., 2., 5., 10., 20.)
BENCH_DISTANCES = (.1, 1., 5., 10., 25., 50., 100.)
BENCH_SPEED = 600.
BENCH_ACCEL = 2000.


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def pair(value):
    return isinstance(value, (list, tuple)) and len(value) == 2 and all(number(v) for v in value)


class _ObservedEndstop:
    def __init__(self, original):
        self.original = original
        self.trigger_time = None
        self.completion = None

    def __getattr__(self, name):
        return getattr(self.original, name)

    def home_wait(self, end_time):
        self.trigger_time = self.original.home_wait(end_time)
        return self.trigger_time

    def home_start(self, *args, **kwargs):
        self.completion = self.original.home_start(*args, **kwargs)
        return self.completion


class _PairToolhead:
    """Only the two PITB steppers, exposing the reviewed manual-home API."""
    # Keep less than 1 mm of motion queued at 20 mm/s. After the first
    # independently stopped motor reports, only the remaining squaring
    # allowance is generated for the other. No full-stroke queue is sent.
    SEGMENT = .010
    LEAD = .025

    def __init__(self, controller, observed):
        self.controller = controller
        self.observed = observed
        self.position = 0.
        self.time = max(manual.next_cmd_time for manual in controller.manuals)
        self.squaring_limit = False

    def get_position(self):
        return [self.position, 0., 0., 0.]

    def set_position(self, position, homing_axes=()):
        self.position = position[0]
        for index, sign in enumerate(SIGNS):
            self.controller.originals[index]['do_set_position'](position[0] * sign)

    def flush_step_generation(self):
        self.controller.toolhead.flush_step_generation()

    def get_last_move_time(self):
        return self.time

    def dwell(self, delay):
        self.time += max(0., delay)

    def drip_move(self, position, speed, completion):
        controller = self.controller
        from .force_move import calc_move_time
        axis_r, accel_t, cruise_t, cruise_v = calc_move_time(position[0], speed, controller.home_accel)
        start = self.time
        end = start + 2 * accel_t + cruise_t
        limit = end
        first_seen = False
        # A single independent MCU endstop owns each motor's stop signal.
        # Appending a trapezoid does not transmit its steps: generate/flush
        # only small slices, as in the pinned native toolhead's drip path.
        for manual, sign in zip(controller.manuals, SIGNS):
            manual.trapq_append(manual.trapq, start, accel_t, cruise_t, accel_t,
                                0., 0., 0., axis_r * sign, 0., 0.,
                                0., cruise_v, controller.home_accel, 0xFFFFFFFF)
        try:
            while self.time < limit:
                completed = [value.completion.test() for value in self.observed]
                if all(completed):
                    break
                if any(completed) and not first_seen:
                    first_seen = True
                    # Include already queued motion in the 2 mm allowance.
                    queued_margin = (self.LEAD + self.SEGMENT) * speed
                    remaining = max(0., controller.max_skew - queued_margin)
                    limit = min(end, self.time + remaining / speed)
                if controller.printer.is_shutdown():
                    raise controller.printer.command_error('Printer shut down during dock homing')
                now = controller.reactor.monotonic()
                estimate = controller.steppers[0].get_mcu().estimated_print_time(now)
                wait = self.time - estimate - self.LEAD
                if wait > .000001:
                    controller.reactor.pause(now + min(wait, self.SEGMENT))
                    continue
                next_time = min(self.time + self.SEGMENT, limit)
                for manual in controller.manuals:
                    manual.rail.generate_steps(next_time)
                controller.toolhead.note_mcu_movequeue_activity(next_time, set_step_gen_time=True)
                controller.toolhead._advance_move_time(next_time)
                controller.toolhead.flush_step_generation()
                self.time = next_time
            self.squaring_limit = first_seen and not all(value.completion.test() for value in self.observed)
        finally:
            for manual in controller.manuals:
                # Clear the ungenerated remainder before native home_wait
                # resets stepcompress and reads each actual MCU halt count.
                manual.trapq_finalize_moves(manual.trapq, controller.reactor.NEVER, 0.)
                manual.next_cmd_time = self.time
        self.position = position[0]

    def get_kinematics(self):
        return self

    def get_steppers(self):
        return self.controller.steppers

    def calc_position(self, values):
        return [values[self.controller.steppers[0].get_name()], 0., 0.]


class DockMotion:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.current = config.getfloat('test_current', .8, above=0., maxval=1.2)
        self.default_current = self.current
        self.travel_max = config.getfloat('travel_max', 380., minval=10., maxval=400.)
        self.home_speed = config.getfloat('home_speed', 20., minval=12., maxval=40.)
        self.default_home_speed = self.home_speed
        self.home_accel = config.getfloat('home_accel', 100., minval=20., maxval=200.)
        self.max_skew = config.getfloat('max_skew', 2., minval=.1, maxval=2.)
        self.path = Path(config.get('calibration_path'))
        self.last_pose = None
        self.last_seek = None
        self.motor_model = config.get('motor_model')
        self.available = self.armed = self.referenced = self.busy = False
        self.manual_up = False
        self.manual_up_position = None
        self.manual_down = None
        self.bench_last_move = None
        self.manual_alignment = False
        self.alignment_xy = None
        self.reason = 'Dock 2 controller is starting'
        self.error = None
        self.position = [0., 0.]
        self.data = {'schema': 1, 'fingerprint': None, 'proofs': [False, False], 'sgt': [0, 0], 'down': None}
        self.requests = {}
        self.last_request = None
        self.guard = self.toolhead = None
        self.manuals = self.drivers = self.endstops = None
        # Allocate endstop OIDs while configuration is being read, before
        # MCU identify/configuration. Optional pruning has already happened.
        sections = ['manual_stepper ' + name for name in NAMES]
        sections += ['tmc5160 manual_stepper ' + name for name in NAMES]
        if config.has_section('u1x8_adock_y_guard') and all(config.has_section(name) for name in sections):
            self.manuals = [self.printer.load_object(config, name) for name in sections[:2]]
            self.drivers = [self.printer.load_object(config, name) for name in sections[2:]]
            pins = self.printer.lookup_object('pins')
            query = self.printer.load_object(config, 'query_endstops')
            self.endstops = [pins.setup_pin('endstop', 'tmc5160_' + name + ':virtual_endstop') for name in NAMES]
            for index, endstop in enumerate(self.endstops):
                endstop.add_stepper(self.manuals[index].steppers[0])
                query.register_endstop(endstop, ('dock2_left', 'dock2_right')[index])
        self.printer.register_event_handler('klippy:connect', self._connect)
        self.printer.register_event_handler('klippy:shutdown', self._lost)
        self.printer.register_event_handler('klippy:disconnect', self._lost)
        self.printer.register_event_handler('stepper_enable:motor_off', self._lost)
        self.gcode.register_command('UX_DOCK_MOTION', self.cmd_motion)
        self.gcode.register_command('UX_DOCK_PROBE', self.cmd_probe)
        self.gcode.register_command('UX_DOCK_SGT', self.cmd_sgt)
        self.gcode.register_command('UX_DOCK_LIFT_TEST', self.cmd_lift_test)
        self.gcode.register_command('UX_DOCK_TUNE', self.cmd_tune)
        self.gcode.register_command('UX_DOCK_INVALIDATE_POSITION', self.cmd_invalidate)
        self.gcode.register_command('UX_DOCK_CARRIAGE_RELEASE', self.cmd_carriage_release)
        self.gcode.register_command('UX_DOCK_STATUS', self.cmd_status)

    def _lost(self, *args):
        self.manual_alignment = False
        self.armed = self.referenced = False
        self.manual_up = False
        self.manual_up_position = None
        self.manual_down = None
        self.reason = 'Position lost; enable, then set the manual UP/DOWN endpoints again'
        # Keep a completed-position hint across power-off under the braked-
        # actuator assumption. Every motion invalidates it before queuing;
        # interruption during a move therefore cannot retain an old pose.

    def _blocked(self, *args, **kwargs):
        raise self.printer.command_error('Dock 2 bench owns the PITB motors; use the Dock controls or UX_DOCK_MOTION')

    def _pickup_blocked(self, *args, **kwargs):
        raise self.printer.command_error('Dock 2 pickup remains unqualified during actuator commissioning')

    def _connect(self):
        self.guard = self.printer.lookup_object('u1x8_adock_y_guard', None)
        self.toolhead = self.printer.lookup_object('toolhead')
        if self.guard is None:
            self.reason = 'Select AUX test mode to enable the carriage Y guard'
            return
        if self.manuals is None or self.drivers is None or self.endstops is None:
            self.reason = 'PITB1 is missing; optional startup is preserved'
            return
        from . import homing, tmc, tmc5160, manual_stepper
        import mcu, stepper, toolhead
        for name, module in (('homing', homing), ('tmc', tmc), ('tmc5160', tmc5160), ('manual_stepper', manual_stepper)):
            if hashlib.sha256(Path(inspect.getsourcefile(module)).read_bytes()).hexdigest() != NATIVE[name]:
                self.error = 'Unreviewed native motion source: ' + name
                return
        for name, module in (('mcu', mcu), ('stepper', stepper), ('toolhead', toolhead)):
            if hashlib.sha256(Path(inspect.getsourcefile(module)).read_bytes()).hexdigest() != CORE_NATIVE[name]:
                self.error = 'Unreviewed native motion source: ' + name
                return
        self.homing = homing
        self.steppers = [obj.steppers[0] for obj in self.manuals]
        if (any(len(obj.steppers) != 1 for obj in self.manuals)
                or len({id(s.get_mcu()) for s in self.steppers}) != 1):
            self.error = 'Expected exactly two steppers on PITB1'
            return
        self.enables = [self.printer.lookup_object('stepper_enable').lookup_enable(s.get_name()) for s in self.steppers]
        for enable in self.enables:
            enable.register_state_callback(lambda print_time, enabled: self._lost() if not enabled else None)
        self.originals = [{name: getattr(obj, name) for name in ('do_move', 'do_set_position', 'do_enable', 'do_homing_move')}
                          for obj in self.manuals]
        try:
            settings = self.printer.lookup_object('configfile').get_status(self.reactor.monotonic())['settings']
            identity = {'model': self.motor_model, 'current': self.current, 'home_speed': self.home_speed,
                        'home_accel': self.home_accel, 'signs': SIGNS,
                        'motors': [settings['manual_stepper ' + name] for name in NAMES],
                        'drivers': [settings['tmc5160 manual_stepper ' + name] for name in NAMES]}
            self.fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
            self._read_data()
            self._read_pose()
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.error = 'Dock calibration/configuration unavailable: ' + str(error)
            return
        # Native MANUAL_STEPPER handlers resolve these methods dynamically.
        # Block raw motion/reset/disable so a later command cannot silently
        # invalidate the controller's UP reference or saved DOWN coordinates.
        for manual in self.manuals:
            for name in self.originals[0]:
                setattr(manual, name, self._blocked)
        preview = self.printer.lookup_object('u1x8_adock_preview', None)
        if preview is not None:
            preview.clear_plan(); preview.disarm_bench()
            preview.check_bench_state = self._pickup_blocked
        self.available = True
        self.reason = 'Prepare the empty carriage at the clear front corner, then enable Dock 2'

    def _read_data(self):
        if not self.path.exists():
            self.data['fingerprint'] = self.fingerprint
            return
        if self.path.is_symlink() or self.path.stat().st_size > 16384:
            raise ValueError('Unexpected calibration file')
        value = json.loads(self.path.read_text())
        if not isinstance(value, dict): raise ValueError('Unexpected dock calibration')
        profile = value.get('profile', {'speed': self.default_home_speed, 'current': self.default_current})
        if (set(value) != (set(self.data) if value.get('schema') == 1 else set(self.data) | {'profile'})
                or value.get('schema') not in (1, 2) or not isinstance(profile, dict)
                or set(profile) != {'speed', 'current'} or any(not number(v) for v in profile.values())
                or not 10 <= profile['speed'] <= 40 or not .6 <= profile['current'] <= 1.2):
            raise ValueError('Unexpected dock tuning profile')
        value = dict(value); value.pop('profile', None); value['schema'] = 1
        if (set(value) != set(self.data) or value['schema'] != 1 or value['fingerprint'] != self.fingerprint
                or not isinstance(value['proofs'], list) or len(value['proofs']) != 2
                or any(type(v) is not bool for v in value['proofs'])
                or not isinstance(value['sgt'], list) or len(value['sgt']) != 2
                or any(type(v) is not int or not -64 <= v <= 63 for v in value['sgt'])
                or not (value['down'] is None or pair(value['down']) and all(5 <= v <= self.travel_max for v in value['down']))):
            raise ValueError('Calibration belongs to a different motor/configuration or is malformed; retain it for review')
        self.data = value
        self.home_speed, self.current = profile['speed'], profile['current']

    def _save_data(self):
        if self.path.is_symlink() or self.path.parent.is_symlink() or not self.path.parent.is_dir():
            raise self.printer.command_error('Dock calibration directory is unavailable')
        temporary = None
        try:
            if self.path.exists():
                previous = self.path.read_bytes()
                history = self.path.with_name(self.path.name + '.history')
                if history.is_symlink():
                    raise self.printer.command_error('Unexpected calibration history directory')
                history.mkdir(mode=0o700, exist_ok=True)
                snapshot = history / (hashlib.sha256(previous).hexdigest() + '.json')
                if not snapshot.exists():
                    with snapshot.open('xb') as old:
                        old.write(previous); old.flush(); os.fsync(old.fileno())
            fd, temporary = tempfile.mkstemp(prefix='.dock-cal-', dir=str(self.path.parent))
            with os.fdopen(fd, 'w') as stream:
                saved = dict(self.data, schema=2, profile={'speed': self.home_speed, 'current': self.current})
                json.dump(saved, stream, sort_keys=True, indent=2); stream.write('\n')
                stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, str(self.path))
        finally:
            if temporary is not None and os.path.exists(temporary): os.unlink(temporary)

    def _read_pose(self):
        # A retained braked position is a clearance hint, never an UP reference.
        self.last_pose = None
        path = self.path.with_name('dock2-last-pose.json')
        if not path.exists(): return
        try:
            if path.is_symlink() or path.stat().st_size > 4096: return
            value = json.loads(path.read_text())
            position = value.get('position')
            if (value.get('schema') == 1 and value.get('phase') == 'stationary'
                    and value.get('fingerprint') == self.fingerprint and value.get('sgt') == self.data['sgt']
                    and value.get('profile') == {'speed': self.home_speed, 'current': self.current}
                    and pair(position) and all(0 <= v <= self.travel_max for v in position)
                    and abs(position[0] - position[1]) <= self.max_skew + .01):
                self.last_pose = list(position)
        except (OSError, ValueError, TypeError, AttributeError):
            return

    def _write_pose(self, position):
        path = self.path.with_name('dock2-last-pose.json')
        if path.is_symlink() or path.parent.is_symlink() or not path.parent.is_dir():
            raise self.printer.command_error('Dock position journal is unavailable')
        value = dict(schema=1, fingerprint=self.fingerprint, sgt=list(self.data['sgt']),
                     profile={'speed': self.home_speed, 'current': self.current},
                     phase='stationary' if position is not None else 'unknown', position=position)
        temporary = None
        try:
            fd, temporary = tempfile.mkstemp(prefix='.dock-pose-', dir=str(path.parent))
            with os.fdopen(fd, 'w') as stream:
                json.dump(value, stream, sort_keys=True); stream.write('\n')
                stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, str(path))
            # Make the invalidation durable before any new steps are queued.
            fd = os.open(str(path.parent), os.O_RDONLY | os.O_DIRECTORY)
            try: os.fsync(fd)
            finally: os.close(fd)
            self.last_pose = list(position) if position is not None else None
        finally:
            if temporary is not None and os.path.exists(temporary): os.unlink(temporary)

    def _alignment_ready(self):
        # Informational only for the attended manual bench. Releasing XY no
        # longer changes the dock's movement permissions or speed selections.
        if not getattr(self, 'manual_alignment', False): return False
        xy = getattr(self, 'alignment_xy', None)
        if getattr(self.guard, 'prepared', False) or not xy or any(e.is_motor_enabled() for e in xy):
            self.manual_alignment = False
        return self.manual_alignment

    def _bench_environment(self, require_armed=True):
        if not self.available or self.error or self.printer.is_shutdown():
            raise self.printer.command_error(self.error or 'Dock controller unavailable')
        stats = self.printer.lookup_object('print_stats', None)
        if stats is None:
            raise self.printer.command_error('Print status is unavailable')
        if stats.get_status(self.reactor.monotonic()).get('state') in ('printing', 'paused'):
            raise self.printer.command_error('Finish or cancel the print before manual dock testing')
        if require_armed: self._holding_ready()

    def _holding_ready(self):
        if not self.armed or any(not enable.is_motor_enabled() for enable in self.enables):
            self._lost(); raise self.printer.command_error('Dock motors lost holding; enable and set the endpoints again')
        for driver in self.drivers:
            values = driver.get_status(self.reactor.monotonic())
            if any(not number(values.get(key)) or abs(values[key] - self.current) > .03 for key in ('run_current', 'hold_current')):
                self._lost(); raise self.printer.command_error('PITB current changed; dock position invalidated')

    def _environment(self, require_armed=False):
        if not self.available or self.error or self.printer.is_shutdown():
            raise self.printer.command_error(self.error or 'Dock controller unavailable')
        self.guard._idle_and_cold()
        if self.guard._stock_state() is not None:
            raise self.printer.command_error('Park all four stock tools before moving Dock 2')
        self.guard.require_ready()
        if not 0 <= self.toolhead.get_position()[1] <= 1.01:
            raise self.printer.command_error('Put the empty carriage at machine Y0..Y1 before moving the dock')
        if require_armed:
            self._holding_ready()

    def _positions(self):
        return [-obj.rail.get_commanded_position() * sign for obj, sign in zip(self.manuals, SIGNS)]

    def _enable(self):
        self._bench_environment(require_armed=False)
        if self.armed:
            return
        self.toolhead.wait_moves()
        for name in NAMES:
            self.gcode.run_script_from_command('SET_TMC_CURRENT STEPPER=%s CURRENT=%.4f HOLDCURRENT=%.4f' % (name, self.current, self.current))
        for original in self.originals:
            original['do_enable'](True); original['do_set_position'](0.)
        self.position = [0., 0.]
        self.armed = True; self.referenced = False
        self.manual_alignment = False
        self.manual_up = False; self.manual_up_position = self.manual_down = None
        self.reason = 'Motors enabled. Trim and jog, then Set UP and Set DOWN at the desired endpoints.'

    def _move(self, target, speed, accel=5., referenced=None, sample=None, bench=False):
        if bench: self._bench_environment()
        else: self._environment(require_armed=True)
        known = self.referenced if referenced is None else referenced
        speed_limit = BENCH_SPEED if bench else 20.
        if (not pair(target) or not number(speed) or not 0 < speed <= speed_limit
                or not number(accel) or accel <= 0 or bench and accel > BENCH_ACCEL):
            raise self.printer.command_error('Invalid dock movement')
        if not bench:
            low, high = (0., self.travel_max) if known else (-50., 50.)
            if any(not low <= value <= high for value in target):
                raise self.printer.command_error('Dock move exceeds the referenced travel limits')
        # Manual test jogs are finite relative moves. Their accumulated step
        # count and taught span are not interpreted as physical endstops.
        if not bench and abs(target[0] - target[1]) > self.max_skew + .01:
            raise self.printer.command_error('Accumulated left/right trim exceeds the squaring allowance')
        self._write_pose(None)
        self.toolhead.wait_moves()
        for i, sign in enumerate(SIGNS):
            native_target = -target[i] * sign
            # An inactive trim side / repeated full endpoint has zero travel.
            # Do not send a zero-length accelerated profile to force_move.
            if abs(native_target - self.manuals[i].rail.get_commanded_position()) > 1.e-9:
                self.bench_move_queued = True
                self.originals[i]['do_move'](native_target, speed, accel, sync=False)
        for manual in self.manuals:
            manual.sync_print_time()
        # The full finite free-travel move is already generated/queued. SPI
        # sampling cannot starve a streamed homing path; that path is not used.
        timer = self.reactor.register_timer(sample, self.reactor.NOW) if sample is not None else None
        try:self.toolhead.wait_moves()
        finally:
            if timer is not None:self.reactor.unregister_timer(timer)
        self.position = self._positions()
        if bench: self._bench_environment()
        else: self._environment(require_armed=True)
        if known and not bench: self._write_pose(list(self.position))

    def _set_manual_endpoint(self, which):
        self._bench_environment()
        self.toolhead.wait_moves()
        up = getattr(self, 'manual_up_position', None)
        down = getattr(self, 'manual_down', None)
        # Once a pair is complete, either SET starts a fresh pair. Repeating
        # the same first SET also re-anchors that pair. The opposite next SET
        # completes it, so both endpoints can exist at the same time.
        fresh = (up is not None and down is not None or up is None and down is None
                 or which == 'up' and up is not None or which == 'down' and down is not None)
        self._write_pose(None)
        if fresh:
            for original in self.originals: original['do_set_position'](0.)
            self.position = [0., 0.]
            self.manual_up_position = self.manual_down = None
            self.bench_last_move = None
        else:
            self.position = self._positions()
        if which == 'up': self.manual_up_position = list(self.position)
        else: self.manual_down = list(self.position)
        self.manual_up = self.manual_up_position is not None
        self.referenced = False
        paired = self.manual_up_position is not None and self.manual_down is not None
        self.reason = ('UP/DOWN pair set. Full test moves are ready.' if paired else
                       '%s set; old %s cleared. Jog to %s and SET it.' %
                       (which.upper(), 'DOWN' if which == 'up' else 'UP', 'DOWN' if which == 'up' else 'UP'))

    def _set_manual_up(self):
        self._set_manual_endpoint('up')

    def _disable_bench(self):
        # Explicit idle action. Never presented as an emergency stop: it
        # releases holding torque on the temporary unbraked motors.
        if not self.available:
            raise self.printer.command_error('PITB motors are unavailable')
        self.toolhead.wait_moves()
        self._write_pose(None)
        self._lost()
        for original in self.originals:
            original['do_enable'](False)
        self.reason = 'Steppers disabled; endpoints cleared. Support the dock before release.'

    def _bench_jog(self, gcmd):
        self._bench_environment()
        if set(gcmd.get_command_parameters()) - {'ACTION', 'REQUEST_ID', 'DISTANCE', 'SPEED', 'ACCEL', 'TARGET', 'DIRECTION'}:
            raise gcmd.error('Unexpected bench move parameter')
        distance = gcmd.get_float('DISTANCE')
        speed = gcmd.get_float('SPEED')
        accel = gcmd.get_float('ACCEL')
        target = gcmd.get('TARGET', 'BOTH')
        direction = gcmd.get('DIRECTION', '')
        if (distance not in BENCH_DISTANCES or not number(speed) or not 1 <= speed <= BENCH_SPEED
                or not number(accel) or not 5 <= accel <= BENCH_ACCEL
                or target not in ('BOTH', 'LEFT', 'RIGHT') or direction not in ('UP', 'DOWN')):
            raise gcmd.error('Invalid manual bench move')
        if target != 'BOTH' and (distance > 1 or speed > 5 or accel > 5):
            raise gcmd.error('Trim is limited to 1 mm, 5 mm/s and 5 mm/s2')
        changed = range(2) if target == 'BOTH' else [('LEFT', 'RIGHT').index(target)]
        positions = list(self.position)
        for index in changed:
            value = positions[index] + distance * (-1 if direction == 'UP' else 1)
            positions[index] = value
        self._move(positions, speed, accel, referenced=False, bench=True)
        peak = min(speed, math.sqrt(distance * accel))
        self.bench_last_move = dict(distance=distance, speed=speed, accel=accel,
                                    peak_speed=peak, target=target, direction=direction)
        self.reason = 'Manual jog complete. SET either end to start a fresh UP/DOWN pair.'
        gcmd.respond_info('Bench %s %s: %.1f mm; selected %.1f mm/s, %.1f mm/s2; profile peak %.1f mm/s. No StallGuard stop. Position is step counting, not encoder feedback.' %
                         (target, direction, distance, speed, accel, peak))

    def _bench_endpoint(self, gcmd, action):
        self._bench_environment()
        expected = {'ACTION', 'REQUEST_ID'}
        if action == 'bench_set_down':
            if set(gcmd.get_command_parameters()) - expected:
                raise gcmd.error('Unexpected Set DOWN parameter')
            self._set_manual_endpoint('down')
            return
        if getattr(self, 'manual_down', None) is None or getattr(self, 'manual_up_position', None) is None:
            raise gcmd.error('Set the other endpoint to complete the new UP/DOWN pair')
        if set(gcmd.get_command_parameters()) - (expected | {'SPEED', 'ACCEL'}):
            raise gcmd.error('Unexpected full move parameter')
        speed, accel = gcmd.get_float('SPEED'), gcmd.get_float('ACCEL')
        if not number(speed) or not 1 <= speed <= BENCH_SPEED or not number(accel) or not 5 <= accel <= BENCH_ACCEL:
            raise gcmd.error('Invalid full test speed or acceleration')
        target = list(self.manual_up_position if action == 'bench_up' else self.manual_down)
        distance = max(abs(a-b) for a,b in zip(target, self.position))
        self._move(target, speed, accel, referenced=False, bench=True)
        self.bench_last_move = dict(distance=distance, speed=speed, accel=accel,
                                    peak_speed=min(speed, math.sqrt(distance*accel)), target='BOTH',
                                    direction='UP' if action == 'bench_up' else 'DOWN')
        self.reason = 'Full manual test complete. Compare the physical position and level.'
        gcmd.respond_info('Full bench %s: %.1f mm, selected %.1f mm/s at %.1f mm/s2; profile peak %.1f mm/s. Step-counted manual endpoints.' %
                         (self.bench_last_move['direction'], distance, speed, accel, self.bench_last_move['peak_speed']))

    def _registers(self):
        return [{name: driver.mcu_tmc.get_fields().registers[name] for name in
                 ('GCONF', 'TCOOLTHRS', 'THIGH', 'TPWMTHRS', 'COOLCONF')}
                for driver in self.drivers]

    def _seek(self, indices, distance):
        """Independent MCU stops; bounded extra travel of the second side."""
        self._environment(require_armed=True)
        if not number(distance) or not 0 < distance <= self.travel_max + 20:
            raise self.printer.command_error('Invalid dock seek distance')
        # Preserve the queued-motion skew bound from the 40 mm/s seek update.
        if self.home_speed * (_PairToolhead.LEAD + _PairToolhead.SEGMENT) >= self.max_skew:
            raise self.printer.command_error('Seek speed leaves no queued-motion squaring allowance')
        self._write_pose(None)
        self.toolhead.wait_moves()
        self.toolhead.dwell(2.); self.toolhead.wait_moves()
        before = [stepper.get_mcu_position() for stepper in self.steppers]
        before_position = list(self.position)
        for manual in self.manuals:
            manual.sync_print_time()
        observed = [_ObservedEndstop(self.endstops[i]) for i in indices]
        group = _PairToolhead(self, observed)
        group.set_position([0., 0., 0., 0.])
        controller = self
        class ObservedMove(self.homing.HomingMove):
            def get_mcu_endstops(self):
                return [controller.endstops[i] for i in indices]
        hmove = ObservedMove(self.printer, list(zip(observed, ['dock2_' + str(i) for i in indices])), group)
        saved = self._registers()
        try:
            hmove.homing_move([distance, 0., 0., 0.], self.home_speed, check_triggered=False)
        finally:
            # Native events normally restore these fields. Also cover failures
            # in an early event handler, before native cleanup was reached.
            for driver, values in zip(self.drivers, saved):
                for register, value in values.items():
                    driver.mcu_tmc.get_fields().registers[register] = value
                    driver.mcu_tmc.set_register(register, value)
        self.toolhead.wait_moves()
        delta = [(s.get_mcu_position() - start) * s.get_step_dist() * sign
                 for s, start, sign in zip(self.steppers, before, SIGNS)]
        target = [start - travelled for start, travelled in zip(before_position, delta)]
        for i, sign in enumerate(SIGNS):
            self.originals[i]['do_set_position'](-target[i] * sign)
        self.position = target
        triggered = {i for i, value in zip(indices, observed) if value.trigger_time is not None and value.trigger_time > 0}
        if any(not number(value) or value < -.1 or value > distance + .5 for value in delta):
            raise self.printer.command_error('Unexpected actuator displacement during seek')
        self.last_seek = {'mcu_step_travel_mm': list(delta),
                          'triggered': [('LEFT', 'RIGHT')[i] for i in sorted(triggered)],
                          'speed': self.home_speed, 'search_limit_mm': distance}
        self.gcode.respond_info('Dock 2 seek: LEFT %.3f mm DIAG=%s; RIGHT %.3f mm DIAG=%s. Distances are MCU steps, not physical measurements.' %
                               (delta[0], 0 in triggered, delta[1], 1 in triggered))
        return triggered, delta

    def _home(self):
        self._environment(require_armed=True)
        self.manual_up = False
        self.manual_up_position = None
        self.manual_down = None
        if self.data['proofs'] != [True, True]:
            raise self.printer.command_error('Prove BOTH StallGuard inputs with bounded UX_DOCK_PROBE tests first')
        old_reference, old_position = self.referenced, list(self.position)
        hint = old_position if old_reference else getattr(self, 'last_pose', None)
        if hint is not None and min(hint) < HOME_CLEARANCE:
            if max(hint) + HOME_CLEARANCE > self.travel_max:
                raise self.printer.command_error('Pre-home DOWN clearance would exceed the travel limit')
            self.gcode.respond_info('Last completed position is within 20 mm of UP; moving both sides DOWN 20 mm at 5 mm/s before seeking UP.')
            self._move([v + HOME_CLEARANCE for v in old_position], 5.)
            old_position = list(self.position)
        elif hint is None:
            self.gcode.respond_info('Last position is unknown; no automatic DOWN move. UP search remains unqualified until physical contact is checked.')
        self.referenced = False
        for index, name in enumerate(NAMES):
            self.gcode.run_script_from_command('SET_TMC_FIELD STEPPER=%s FIELD=sgt VALUE=%d' % (name, self.data['sgt'][index]))
        # Before the first DOWN calibration, initial searches are limited to
        # 40 mm per explicit request. Do not launch an unqualified full stroke.
        distance = (min(self.travel_max + 20, max(old_position) + 10) if old_reference else
                    self.travel_max + 20 if self.data['down'] is not None else 40.)
        if hint is not None:
            # A retained near-UP hint can require >40 mm including run-up
            # and a cruise margin; an unknown initial search remains 40 mm.
            estimate = max(hint) + (HOME_CLEARANCE if min(hint) < HOME_CLEARANCE else 0.)
            distance = max(distance, min(self.travel_max + 20, estimate + 10.))
        hit, delta = self._seek([0, 1], distance)
        if not hit:
            self.reason = 'UP stop not reached in %.1f mm; inspect clearance before the next bounded search' % distance
            return
        if min(delta) < .2:
            raise self.printer.command_error('Stall indicated before useful travel; adjust sensitivity or clear the mechanism')
        if hit != {0, 1}:
            raise self.printer.command_error('Second UP stop was not found within the squaring allowance; observed DIAG: %s. Check physical contact and sensitivity.' % ','.join(('LEFT', 'RIGHT')[i] for i in sorted(hit)))
        if abs(delta[0] - delta[1]) > self.max_skew + .1:
            raise self.printer.command_error('UP squaring exceeded the configured allowance')
        for original in self.originals:
            original['do_set_position'](0.)
        self.position = [0., 0.]
        self.referenced = True
        self._move([5., 5.], 5.)
        self.reason = 'UP referenced; dock backed off 5 mm. Verify the physical UP stops before calibrating DOWN.'

    def cmd_probe(self, gcmd):
        side = gcmd.get('SIDE', '').upper()
        if side not in ('LEFT', 'RIGHT'):
            raise gcmd.error('Use SIDE=LEFT or SIDE=RIGHT')
        self._environment(require_armed=True)
        if self.busy: raise gcmd.error('Dock is busy')
        index = ('LEFT', 'RIGHT').index(side)
        self.busy = True; self.referenced = False
        saved = self.drivers[index].mcu_tmc.get_fields().get_field('sgt')
        try:
            self.gcode.run_script_from_command('SET_TMC_FIELD STEPPER=%s FIELD=sgt VALUE=-64' % NAMES[index])
            hit, delta = self._seek([index], 10.)
            if index not in hit or not .2 <= min(delta) < 9.8:
                raise gcmd.error('StallGuard proof failed; no useful early stop. No UP reference was established.')
            self.data['proofs'][index] = True; self._save_data()
            gcmd.respond_info('%s DIAG signal observed after %.3f/%.3f mm. This is a signal test, not an UP home.' % (side, *delta))
        except BaseException:
            self._lost(); raise
        finally:
            try:
                self.gcode.run_script_from_command('SET_TMC_FIELD STEPPER=%s FIELD=sgt VALUE=%d' % (NAMES[index], saved))
            finally:
                self.busy = False

    def cmd_sgt(self, gcmd):
        self._environment(require_armed=True)
        if self.busy: raise gcmd.error('Dock is busy')
        values = [gcmd.get_int(name, old, minval=-64, maxval=63) for name, old in zip(('LEFT', 'RIGHT'), self.data['sgt'])]
        if values != self.data['sgt']:
            self.referenced = False
            self.data['sgt'] = values
            self.data['down'] = None
            self._save_data()
            self._write_pose(None)
            self.reason = 'Sensitivity changed; home UP and recalibrate DOWN'
        gcmd.respond_info('Dock 2 SGT: LEFT=%d RIGHT=%d. Changed sensitivity requires a new UP home and DOWN calibration.' % tuple(values))

    def cmd_lift_test(self, gcmd):
        # Console-only, explicit physical-clearance assertion. This is a
        # finite free-travel move, never an UP reference or homing attempt.
        self._environment(require_armed=True)
        if self.busy: raise gcmd.error('Dock is busy')
        if set(gcmd.get_command_parameters()) != {'CLEAR_UP'} or gcmd.get_float('CLEAR_UP', 0.) < 20.:
            raise gcmd.error('Physically verify at least 20 mm UP clearance, then use CLEAR_UP=20')
        if self.home_speed > 20.: raise gcmd.error('Lift test supports the existing homing speed up to 20 mm/s')
        target = [v - 10. for v in self.position]
        samples, errors = [], []
        def sample(eventtime):
            try:
                motors=[]
                for driver in self.drivers:
                    raw=driver.mcu_tmc.get_register('DRV_STATUS')
                    tstep=driver.mcu_tmc.get_register('TSTEP')
                    motors.append(dict(sg_result=raw & 1023, tstep=tstep,
                                       stationary=bool(raw & (1 << 31)), stallguard=bool(raw & (1 << 24))))
                samples.append(dict(at=eventtime,motors=motors))
            except Exception as error:
                errors.append(str(error));return self.reactor.NEVER
            return self.reactor.monotonic()+.05 if len(samples)<100 else self.reactor.NEVER
        self.busy = True; self.referenced = False
        try:
            self._move(target, self.home_speed, self.home_accel, referenced=False, sample=sample)
            self.reason = 'Lift test completed; measure each side physically, then home UP before using DOWN'
            gcmd.respond_info('Lift test queued 10 mm UP on both motors at %.1f mm/s, %.1f mm/s2, %.3f A RMS, without StallGuard stop action. Measure the actual rise; MCU step counts do not detect slipping.' % (self.home_speed, self.home_accel, self.current))
            gcmd.respond_info('Lift-test driver samples (stationary samples are not running load measurements): '+json.dumps(samples,sort_keys=True))
            if errors:raise gcmd.error('Driver capture failed after the finite lift: '+errors[0])
        except BaseException:
            self._lost(); raise
        finally: self.busy = False

    def cmd_invalidate(self, gcmd):
        if self.busy: raise gcmd.error('Wait for the current dock command to finish')
        self._write_pose(None); self._lost()
        gcmd.respond_info('UP and the retained position hint invalidated. No motor disable or movement was commanded. Inspect and re-enable before further tests.')

    def cmd_tune(self, gcmd):
        self._environment(require_armed=True)
        if self.busy: raise gcmd.error('Dock is busy')
        if set(gcmd.get_command_parameters()) - {'SPEED', 'CURRENT'}:
            raise gcmd.error('Use CURRENT=0.6..1.2 and SPEED=10..40')
        current, speed = gcmd.get_float('CURRENT', self.current), gcmd.get_float('SPEED', self.home_speed)
        if not number(current) or not .6 <= current <= 1.2 or not number(speed) or not 10 <= speed <= 40:
            raise gcmd.error('Use CURRENT=0.6..1.2 and SPEED=10..40')
        if (current, speed) == (self.current, self.home_speed):
            gcmd.respond_info('Profile unchanged: %.3f A RMS, %.1f mm/s.' % (current, speed)); return
        before = self.current, self.home_speed, dict(self.data)
        self._write_pose(None); self.referenced = self.manual_up = False
        self.manual_up_position = self.manual_down = None; self.busy = True
        try:
            self.current, self.home_speed = current, speed
            for name in NAMES:
                self.gcode.run_script_from_command('SET_TMC_CURRENT STEPPER=%s CURRENT=%.4f HOLDCURRENT=%.4f' % (name,current,current))
            self._environment(require_armed=True)
            self.data['down'] = None; self._save_data()
            # Establish local test counters only; preserve the existing trim
            # difference. This does not move either motor or establish UP.
            low = min(self.position); self.position = [v - low for v in self.position]
            for i, sign in enumerate(SIGNS): self.originals[i]['do_set_position'](-self.position[i] * sign)
            self.reason = 'Tuning changed; verify free lift, then retune StallGuard and recalibrate DOWN'
            gcmd.respond_info('PITB run/hold: %.3f A RMS; homing/lift test speed: %.1f mm/s. UP and saved DOWN invalidated; prior calibration retained in history. No movement started.' % (current,speed))
        except BaseException:
            self.current,self.home_speed,self.data = before
            for name in NAMES:
                try:self.gcode.run_script_from_command('SET_TMC_CURRENT STEPPER=%s CURRENT=%.4f HOLDCURRENT=%.4f' % (name,self.current,self.current))
                except Exception:pass
            self._lost(); raise
        finally:self.busy = False

    def cmd_motion(self, gcmd):
        action = gcmd.get('ACTION', '').lower()
        token = gcmd.get('REQUEST_ID', None)
        if action not in ACTIONS or token is not None and re.fullmatch('[0-9a-f]{32}', token) is None:
            raise gcmd.error('Invalid dock action or request ID')
        signature = tuple(sorted(gcmd.get_command_parameters().items()))
        if token in self.requests and token is not None:
            if self.requests[token] != signature: raise gcmd.error('Dock request ID reused with different parameters')
            gcmd.respond_info('Dock request already handled; no repeat movement'); return
        if self.busy: raise gcmd.error('Dock is busy')
        if token is not None:
            self.requests[token] = signature
            if len(self.requests) > 64: self.requests.pop(next(iter(self.requests)))
        if action == 'release_xy':
            self.cmd_carriage_release(gcmd, from_motion=True)
            self.last_request = token
            return
        self._alignment_ready()
        self.bench_move_queued = False
        self.busy = True
        try:
            if action == 'enable': self._enable()
            elif action == 'set_up':
                if set(gcmd.get_command_parameters()) - {'ACTION', 'REQUEST_ID'}: raise gcmd.error('Unexpected Set UP parameter')
                self._set_manual_up()
            elif action == 'disable': self._disable_bench()
            elif action == 'bench_jog': self._bench_jog(gcmd)
            elif action in ('bench_set_down', 'bench_up', 'bench_down'): self._bench_endpoint(gcmd, action)
            elif action == 'home_up': self._home()
            else:
                self._environment(require_armed=True)
                if action == 'jog':
                    distance = gcmd.get_float('DISTANCE'); speed = gcmd.get_float('SPEED')
                    target = gcmd.get('TARGET', 'BOTH'); direction = gcmd.get('DIRECTION', '')
                    if (distance not in DISTANCES or speed not in SPEEDS or target not in ('BOTH', 'LEFT', 'RIGHT')
                            or direction not in ('UP', 'DOWN') or target != 'BOTH' and distance > 1
                            or not self.referenced and distance > 10):
                        raise gcmd.error('Unsupported dock jog preset')
                    changed = range(2) if target == 'BOTH' else [('LEFT', 'RIGHT').index(target)]
                    positions = list(self.position)
                    for index in changed: positions[index] += distance * (-1 if direction == 'UP' else 1)
                    self._move(positions, speed)
                elif not self.referenced:
                    raise gcmd.error('Home UP before using or saving DOWN')
                elif action == 'set_down':
                    if any(not 5 <= value <= self.travel_max for value in self.position):
                        raise gcmd.error('DOWN must be at least 5 mm below UP and inside the travel limit')
                    self.data['down'] = list(self.position); self._save_data()
                elif action == 'go_down':
                    if self.data['down'] is None: raise gcmd.error('No calibrated DOWN position')
                    # Preserve the calibrated left/right difference; do not
                    # reinterpret an absolute MANUAL_STEPPER target as a jog.
                    target = self.data['down']
                    if abs((target[0] - self.position[0]) - (target[1] - self.position[1])) > self.max_skew + .01:
                        raise gcmd.error('DOWN move would exceed the squaring allowance')
                    self._move(target, 10.)
            self.last_request = token
        except BaseException:
            # SET validation never moves a motor; keep the other endpoint and
            # software holding state when rejecting a candidate endpoint.
            manual_action = action in ('set_up', 'bench_set_down', 'bench_jog', 'bench_up', 'bench_down')
            if not manual_action or self.bench_move_queued: self._lost()
            raise
        finally:
            self.busy = False

    def get_status(self, eventtime):
        reason, allowed = self.error or self.reason, []
        if self.available and not self.busy:
            allowed = ['disable']
        if self.available and not self.error and not self.busy:
            try:
                self._alignment_ready()
                self._bench_environment(require_armed=False)
                if not self.armed:
                    allowed = ['enable', 'disable']; reason = 'Enable dock motors to jog or teach UP/DOWN.'
                else:
                    self._holding_ready()
                    allowed = ['set_up', 'disable', 'bench_jog', 'bench_set_down', 'release_xy']
                    if getattr(self, 'manual_up_position', None) is not None and getattr(self, 'manual_down', None) is not None:
                        allowed.extend(('bench_up', 'bench_down'))
                    reason = self.reason
            except self.printer.command_error as error:
                reason = str(error)
        return {'version': VERSION, 'revision': REVISION, 'available': self.available, 'armed': self.armed,
                'referenced': self.referenced, 'busy': self.busy,
                'manual_alignment': getattr(self, 'manual_alignment', False),
                'manual_up': getattr(self, 'manual_up', False), 'bench_travel': None, 'manual_up_position': getattr(self, 'manual_up_position', None), 'manual_down': getattr(self, 'manual_down', None),
                'bench_last_move': getattr(self, 'bench_last_move', None),
                'position': list(self.position) if self.referenced or self.armed else None,
                'down_position': self.data['down'], 'guard_y_max': self.guard.rear_y if self.guard is not None else None,
                'travel_max': self.travel_max, 'reason': reason, 'allowed': allowed,
                'proofs': self.data['proofs'], 'sgt': self.data['sgt'],
                'last_known_position': getattr(self, 'last_pose', None),
                'last_seek': getattr(self, 'last_seek', None), 'prehome_clearance_mm': HOME_CLEARANCE,
                'profile': {'current': self.current, 'speed': self.home_speed},
                'pickup_qualified': False, 'dock3_enabled': False, 'last_request': self.last_request}

    def cmd_carriage_release(self, gcmd, from_motion=False):
        allowed_parameters = {'ACTION', 'REQUEST_ID'} if from_motion else set()
        if set(gcmd.get_command_parameters()) - allowed_parameters:
            raise gcmd.error('UX_DOCK_CARRIAGE_RELEASE takes no parameters')
        if self.busy:
            raise gcmd.error('Wait for the dock move to finish before releasing XY')
        if not self.available or self.error or not self.armed or any(not e.is_motor_enabled() for e in self.enables):
            raise gcmd.error('Enable both PITB dock motors before releasing the carriage')
        self._bench_environment()
        kin = self.toolhead.get_kinematics()
        if not all(callable(getattr(kin, name, None)) for name in ('note_x_not_homed', 'note_y_not_homed')):
            raise gcmd.error('Native U1 XY homing invalidation is unavailable')
        stepper_enable = self.printer.lookup_object('stepper_enable')
        xy = [stepper_enable.lookup_enable(name) for name in ('stepper_x', 'stepper_y')]
        if any(e is dock for e in xy for dock in self.enables):
            raise gcmd.error('Carriage and PITB enable identities overlap')
        self.busy = True
        try:
            self.toolhead.wait_moves()
            # Invalidate software XY BEFORE releasing physical holding torque.
            # No global motor_off event: PITB and Z remain enabled.
            self.guard._lock()
            kin.note_x_not_homed()
            kin.note_y_not_homed()
            for name in ('stepper_x', 'stepper_y'):
                stepper_enable.motor_debug_enable(name, 0)
            self.toolhead.wait_moves()
            if any(not e.is_motor_enabled() for e in self.enables):
                self._lost()
                raise gcmd.error('PITB holding state changed during carriage release')
            self.alignment_xy = xy
            self.manual_alignment = True
            self.reason = 'X/Y released. Dock test controls remain available.'
            gcmd.respond_info('U1 X/Y released. PITB and Z unchanged; manual dock jogs, SET and full test moves remain available. Check physical clearance directly. XY remains unhomed for printer movement until UX_ADOCK_GUARD_PREPARE FRONT_CLEAR=1.')
        finally:
            self.busy = False

    def cmd_status(self, gcmd):
        gcmd.respond_info(json.dumps(self.get_status(self.reactor.monotonic()), sort_keys=True))


def load_config(config):
    return DockMotion(config)
