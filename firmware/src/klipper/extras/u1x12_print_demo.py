"""Attended X12 print exchange using real head-side latch feedback."""

import json
import logging
import math
import socket
import struct
import uuid

from .u1x8_adock_preview import make_path
from .u1x12_print_frame import USB_SLOTS, apply_offset, extruder_name, load_tool_frame


DOCK_SOCKET = '/run/u1x12-print/docks.sock'
LIFT_STATUS = 'u1x12_print/lift_status'
CLEAR_Z = 10.
RESTORE_LIFT = 3.
NOZZLE_MAX = 240.
APPROACH_VERSION = '0.1.1'
PRIME_VERSION = '0.1.2'
CANCEL_VERSION = '0.1.0'


def bank_for(tool):
    return 1 + (tool - 1) // 4


class PrintDockLink:
    def __init__(self, printer):
        self.reactor = printer.get_reactor()
        self.connection = None
        self.session = uuid.uuid4().hex
        self.step = 0
        self.pending = None
        self.buffer = b''

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def open(self):
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(.2)
            connection.connect(DOCK_SOCKET)
            peer = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            if struct.unpack('3i', peer)[1] != 0:
                raise ValueError('Start the local attended dock worker as root.')
            connection.setblocking(False)
            self.connection = connection
        except (OSError, ValueError):
            connection.close()
            raise

    def peer_alive(self):
        if self.connection is None:
            return False
        if self.pending is not None:
            return True
        try:
            self.connection.recv(1, socket.MSG_PEEK)
        except BlockingIOError:
            return True
        except OSError:
            return False
        return False

    def call(self, action, check, bank=None):
        self.step += 1
        message = {'session': self.session, 'step': self.step, 'action': action}
        if bank is not None:
            message['dock'] = bank
        self.pending = message
        deadline = self.reactor.monotonic() + 18.
        try:
            self.connection.sendall(json.dumps(message).encode() + b'\n')
            while b'\n' not in self.buffer:
                check()
                now = self.reactor.monotonic()
                if now >= deadline:
                    raise ValueError(f'Dock worker timed out on {action}.')
                try:
                    packet = self.connection.recv(4096)
                except BlockingIOError:
                    self.reactor.pause(now + .025)
                    continue
                if not packet:
                    raise ValueError('The attended dock worker disconnected.')
                self.buffer += packet
                if len(self.buffer) > 8192:
                    raise ValueError('Invalid reply from the dock worker.')
            line, self.buffer = self.buffer.split(b'\n', 1)
            reply = json.loads(line)
            if not isinstance(reply, dict):
                raise ValueError('Invalid reply from the dock worker.')
            if reply.get('ok') is not True or reply.get('step') != self.step:
                raise ValueError(reply.get('error', 'The dock acknowledgement changed.'))
            return reply
        finally:
            self.pending = None


class AttendedPrint:
    def __init__(self, owner):
        self.owner = owner
        self.printer = owner.printer
        self.gcode = owner.gcode
        self.reactor = owner.reactor
        self.link = None
        self.phase = 'idle'
        self.fault = None
        self.timer = None
        self.allowed = frozenset()
        self.frames = {}
        self.active = None
        self.targets = {}
        self.aux_authorization = None
        self.aux_snapshot = None
        self.latch_poll = 0.
        self.started_marker = False
        self.stock_switch = False
        self.preheating = None
        self.waiting7 = {}
        self.native_cancel = None
        self.cancelling = False
        self.logged_frames = set()
        self.mesh_step = None
        self.stage_two = self.drop7 = self.overlap = False
        self.cross_guard = self.stage_z = None
        self.gcode.register_command('UX_STAGE_STATUS',self.stage_status)
        self.bench_mode=False
        self.records4=[]
        self.trace4=self.tag4=self.pair4=None
        self.route4=((1, 5, 201.953, 223.026, 0.25), (5, 9, 201.953, 221.026, 0.25), (9, 2, 201.953, 219.026, 0.25), (2, 6, 201.953, 217.026, 0.25), (6, 10, 201.953, 215.026, 0.25), (10, 3, 201.953, 213.026, 0.25), (3, 7, 201.953, 211.026, 0.25), (7, 11, 201.953, 209.026, 0.25), (11, 4, 201.953, 207.026, 0.25), (4, 8, 201.953, 205.026, 0.25), (8, 12, 201.953, 203.026, 0.25), (12, 8, 176.453, 185.026, 0.45), (8, 4, 176.453, 188.526, 0.45), (4, 11, 176.453, 192.026, 0.45), (11, 7, 176.453, 195.526, 0.45), (7, 3, 176.453, 199.026, 0.45), (3, 10, 176.453, 202.526, 0.45), (10, 6, 176.453, 206.026, 0.45), (6, 2, 176.453, 209.526, 0.45), (2, 9, 176.453, 213.026, 0.45), (9, 5, 176.453, 216.526, 0.45), (5, 1, 176.453, 220.026, 0.45), (1, 12, 201.953, 222.026, 0.65), (12, 8, 201.953, 218.526, 0.65), (8, 4, 201.953, 215.026, 0.65), (4, 11, 201.953, 211.526, 0.65), (11, 7, 201.953, 208.026, 0.65), (7, 3, 201.953, 204.526, 0.65), (3, 10, 201.953, 201.026, 0.65), (10, 6, 201.953, 197.526, 0.65), (6, 2, 201.953, 194.026, 0.65), (2, 9, 201.953, 190.526, 0.65), (9, 5, 201.953, 187.026, 0.65), (5, 1, 201.953, 183.526, 0.65))
        self.gcode.register_command('UX_SPLIT_HEAT_STATUS', self.bench_limits)
        self.gcode.register_command('UX_THREE_LAYER_STATUS', self.bench_limits)
        self.gcode.register_command('UX_BENCH_LIMITS', self.bench_limits)
        self.gcode.register_command('UX_BENCH_TIMING', self.bench_timing)
        self.gcode.register_command('UX_BENCH_MARK', self.bench_mark)
        self.gcode.register_command('UX_BENCH_SWAP', self.bench_swap)
        self.gcode.register_command('UX_LATCH_TIMING', self.latch_timing)
        self.timing = []
        self.stage_travel = False
        self.gcode.register_command('UX_TRAVEL_STATUS', self.travel_status)
        self.gcode.register_command('UX_DEMO_MESH', self.demo_mesh)
        self.prime = Prime10(self)
        for name, handler in {
                'UX_DEMO_BEGIN': self.begin, 'UX_DEMO_READY': self.ready,
                'UX_DEMO_TOOL': self.tool, 'UX_DEMO_HEAT': self.heat,
                'UX_DEMO_FINISH': self.finish}.items():
            self.gcode.register_command(name, handler)
        self.printer.lookup_object('webhooks').register_endpoint(LIFT_STATUS, self.lift_status)
        self.printer.register_event_handler('klippy:ready', self.register_cancel)
        self.printer.register_event_handler('klippy:shutdown', self.shutdown)

    @property
    def armed(self):
        return self.phase in ('printing', 'exchange')

    def shutdown(self):
        if self.link is not None:
            self.link.close()

    def fault_stop(self, error):
        if self.fault is not None:
            return
        self.fault = str(error)
        message = 'X12 attended print stopped. ' + self.fault
        logging.error('%s Phase %s. Mounted T%s.', message, self.phase, self.active,
                      exc_info=(type(error), error, error.__traceback__))
        self.phase = 'fault'
        self.shutdown()
        if self.started_marker:
            self.owner.manual_state = 'recovery'
        self.printer.invoke_async_shutdown(message, {})

    def register_cancel(self):
        # At ready, Snapmaker's CANCEL_PRINT macro has already renamed its base command.
        self.native_cancel = self.gcode.register_command('CANCEL_PRINT', None)
        if self.native_cancel is None:
            raise self.printer.config_error('The native CANCEL_PRINT command is unavailable.')
        self.gcode.register_command('CANCEL_PRINT', self.cancel, desc='Cancel the current print')

    def verify_cancellable_print(self):
        sd = self.printing()
        if sd.is_cmd_from_sd():
            raise ValueError('The attended SD-card print requested cancellation from G-code.')
        if (self.phase == 'exchange' or self.link is None or self.link.pending is not None
                or (self.phase == 'printing'
                    and (self.owner.lift != 'UP' or self.owner.active_dock is not None))):
            raise ValueError('Cancel reached an unfinished AUX dock exchange.')
        return sd

    def cancel(self, gcmd):
        self.prime.clear()
        if self.phase == 'fault':
            raise gcmd.error(self.fault, action='cancel')
        if self.phase == 'setup':
            # Only stock startup moves have run. A native probe or flow check
            # can already have aborted after receiving the touchscreen event.
            try:
                return self.native_cancel(gcmd)
            finally:
                self.shutdown()
                self.phase = 'idle'
        if not self.armed:
            return self.native_cancel(gcmd)
        try:
            sd = self.verify_cancellable_print()
            expected_stock = self.active if self.active <= 4 else None
            expected_aux = self.active if self.active > 4 else None
            _, stock = self.stock()
            if (stock != expected_stock
                    or self.head.get_extruder() is not self.frames[self.active][0]):
                raise ValueError('The mounted head changed before cancelling the X12 print.')
            self.assert_aux(expected_aux)
            self.link.call('verify_up', self.check)
            # The same macro still stops SD, drains moves and turns off the heaters.
            # A requested stop changes SD liveness while those operations run.
            self.cancelling = True
            self.native_cancel(gcmd)
            self.check()
            now = self.reactor.monotonic()
            if (sd.is_active() or sd.current_file is not None
                    or self.printer.lookup_object('print_stats').get_status(now)['state'] != 'cancelled'):
                raise ValueError('The native cancel did not close the X12 print.')
            self.owner.require_heaters_off(gcmd)
            self.waiting7.clear()
            for tool in tuple(self.targets):
                self.parked_temp_off(tool)
            self.assert_aux(expected_aux)
            self.link.call('finish', self.check)
            self.shutdown()
            if expected_aux is not None:
                self.owner.manual_state = 'recovery'
                gcmd.respond_info(f'X12 print cancelled. Recover mounted T{self.active} in Toolheads.')
            else:
                self.owner.finish_manual_session()
                self.owner.reset()
            logging.info('X12 attended print cancelled. Tool T%s. Interlock %s.',
                         self.active, self.owner.manual_state)
            self.started_marker = False
            self.phase = 'idle'
        except Exception as exc:
            self.fault_stop(exc)
            raise gcmd.error(str(exc), action='cancel') from None
        finally:
            self.cancelling = False

    def printing(self):
        now = self.reactor.monotonic()
        sd = self.printer.lookup_object('virtual_sdcard')
        stats = self.printer.lookup_object('print_stats').get_status(now)
        paused = self.printer.lookup_object('pause_resume').get_status(now)['is_paused']
        if (self.printer.get_state_message()[1] != 'ready' or stats['state'] != 'printing'
                or paused is not False or not sd.is_active() or sd.must_pause_work):
            raise ValueError('The attended SD-card print is no longer running.')
        return sd

    def from_file(self, gcmd):
        if not self.printing().is_cmd_from_sd():
            raise gcmd.error('Run the attended command from the prepared SD-card print.', action='cancel')

    def check(self):
        if self.fault is not None:
            raise ValueError(self.fault)
        if self.cancelling:
            if self.printer.get_state_message()[1] != 'ready':
                raise ValueError('Klipper lost readiness during the attended cancel.')
        else:
            self.printing()

    def guard_move(self, move):
        if self.bench_mode:
            self.record_move4(move)
        if self.phase == 'printing':
            if self.owner.lift != 'UP' or self.owner.active_dock is not None:
                raise self.printer.command_error('Verify both docks UP before moving within the print.')
            if self.head.get_extruder() is not self.frames[self.active][0]:
                raise self.printer.command_error('The selected print extruder changed outside the X12 toolchange.')
            return
        pending = self.link.pending
        if self.owner.lift=='MOVING' or not self.owner.internal or pending is not None or move.axes_d[3]:
            raise self.printer.command_error('The attended exchange owns carriage movement.')
        if self.owner.lift == 'DOWN':
            if move.axes_d[2] or move.end_pos[1] > self.owner.seated[self.owner.active_dock] + 1e-6:
                raise self.printer.command_error('The requested move exceeds the lowered dock envelope.')

    def begin(self, gcmd):
        try:
            self.from_file(gcmd)
            if (self.phase != 'idle' or self.owner.token is not None or self.owner.manual_state != 'idle'
                    or gcmd.get_int('INITIAL_TOOL', minval=1, maxval=4) != 1):
                raise ValueError('Start the attended demo with stock T1 and the Toolheads interlock released.')
            tools = tuple(int(part) for part in gcmd.get('BENCH_TOOLS' if gcmd.get_int('BENCH',0)==7 else 'TOOLS').split(','))
            if set(tools) - set(range(1, 13)) or 1 not in tools or not any(tool > 4 for tool in tools):
                raise ValueError('Provide the physical tool list from the X12 demo export.')
            self.stage_two = bool(gcmd.get_int('S2_MESH',0,minval=0,maxval=1))
            self.overlap = self.drop7 = False
            self.cross_guard = self.stage_z = None
            self.mesh_step = 'pending' if self.stage_two or gcmd.get_int('MESH_PRIME',0)==1 else None
            if self.mesh_step is None and gcmd.get_int('PRIME10', 0) != 1:
                raise ValueError('Legacy demo file lacks Prime10 recovery. Use a reviewed Prime10 export.')
            self.stage_travel = bool(gcmd.get_int('STAGE_TRAVEL', 0, minval=0, maxval=1))
            self.bench_mode=gcmd.get_int('BENCH',0)==7
            self.trace4=self.tag4=self.pair4=None
            self.index4=0
            self.preheating=None
            self.waiting7.clear()
            self.records4=[]
            self.timing=[]
            if self.bench_mode and (not self.stage_two or not self.stage_travel or tools!=tuple(range(1,13))):
                raise ValueError('Unexpected benchmark setup')
            self.prime.begin(tools)
            self.allowed = frozenset(tools)
            self.head = self.printer.lookup_object('toolhead')
            self.gm = self.printer.lookup_object('gcode_move')
            self.bench = self.printer.lookup_object('u1dd_bench')
            self.latch = self.printer.lookup_object('u1x12_aux_latch')
            self.heaters = self.printer.lookup_object('heaters')
            self.frames = {tool: load_tool_frame(self.printer, tool, self.reactor.monotonic()) for tool in tools}
            self.logged_frames.clear()
            for tool, (extruder, _offset) in self.frames.items():
                if extruder.nozzle_diameter != .4:
                    raise ValueError(f'T{tool} is configured for {extruder.nozzle_diameter:g} mm. '
                                     'This demo is sliced with 0.4 mm nozzles.')
            self.phase = 'setup'
            self.link = PrintDockLink(self.printer)
            self.link.open()
            result = self.link.call('start', self.check)
            if self.stage_two:
                if (not self.stage_travel or result.get('s2')!='0.2.0' or
                        any(type(result.get(k)) is not bool for k in ('overlap','drop7'))):
                    raise ValueError('Use the matching Stage 2 worker and file.')
                self.overlap,self.drop7=result['overlap'],result['drop7']
                gcmd.respond_info('Stage 2 overlap=%s drop7=%s' % (self.overlap,self.drop7))
            if (self.bench_mode != (result.get('bench')=='0.2.7')
                or self.bench_mode and not (self.overlap and self.drop7)):
                raise ValueError('Use matching benchmark worker and G-code')
            self.geometry = {int(bank): values for bank, values in result['geometry'].items()}
            self.station_x = {int(tool): value for tool, value in result['x'].items()}
            if set(self.geometry) != {2, 3} or not all(tool in self.station_x for tool in range(5, 13)):
                raise ValueError('Both racks need their taught pickup geometry.')
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError) as exc:
            self.shutdown()
            self.phase = 'idle'
            raise gcmd.error(str(exc), action='cancel') from None

    def axes(self):
        now = self.reactor.monotonic()
        result = self.head.get_status(now)
        position = self.head.get_position()
        if (set(result['homed_axes']) != set('xyz') or not all(math.isfinite(v) for v in position)
                or self.head.get_kinematics().ignore_check_move_limit is not False):
            raise ValueError('The attended print requires homed XYZ and normal machine limits.')
        return result, position

    def stock(self):
        tools, physically_attached = [], None
        for tool in range(1, 5):
            obj = self.printer.lookup_object(extruder_name(tool))
            state = obj.get_status(self.reactor.monotonic())
            pins = tuple(state[key] for key in ('park_pin', 'active_pin', 'grab_valid_pin'))
            if any(type(pin) is not bool for pin in pins) or state['activating_move'] is not False:
                raise ValueError(f'Stock T{tool} did not provide a stationary sensor reading.')
            if state['state'] == 'ACTIVATE' and pins == (False, True, True) and physically_attached is None:
                if self.head.get_extruder() is not obj:
                    raise ValueError('Stock tool selection and physical attachment disagree.')
                physically_attached = tool
            elif state['state'] != 'PARKED' or pins != (True, False, False):
                raise ValueError(f'Stock T{tool} carriage or park sensor is ambiguous.')
            tools.append((obj, state))
        return tools, physically_attached

    def stock_window(self):
        self.check()
        native, _ = self.axes()
        tools, attached = self.stock()
        return self.head, native, tools, None if attached is None else attached - 1

    def demo_mesh(self, gcmd):
        try:
            self.from_file(gcmd)
            if self.phase != 'setup' or self.mesh_step != 'pending':
                raise ValueError('Expected one X12 mesh after final Z homing.')
            self.mesh_step = 'started'
            self.head.wait_moves()
            self.axes()
            if self.stock()[1] != 1:
                raise ValueError('Start the scan with stock T1 mounted.')
            task = self.printer.lookup_object('print_task_config')
            mesh = self.printer.lookup_object('bed_mesh')
            old_mesh = mesh.z_mesh
            prefs = task.print_task_config
            flag = prefs['auto_bed_leveling']
            if type(flag) is not bool or task.get_status()['auto_bed_leveling'] is not flag:
                raise ValueError('Unexpected U1 leveling preference.')
            objects = self.printer.lookup_object('exclude_object').get_status()['objects']
            if not flag and (not objects or not all(o.get('polygon') for o in objects)
                             or not any(o.get('name','').upper() == 'X12_PRIME_TOWER' for o in objects)
                             or len(objects) < 2):
                raise ValueError('Missing X12 model or tower polygon. Check the export.')
            args = 'ADAPTIVE=0' if flag else 'ADAPTIVE=1 ADAPTIVE_MARGIN=5'
            gcmd.respond_info('X12 mesh starting ' + args)
            # Native coil probing checks the job flag even for explicit commands.
            # Change only the live field for this call. Never save preferences.
            try:
                prefs['auto_bed_leveling'] = True
                self.gcode.run_script_from_command('BED_MESH_CALIBRATE ' + args)
            finally:
                prefs['auto_bed_leveling'] = flag
            self.from_file(gcmd)
            if self.phase != 'setup' or mesh.z_mesh is None or mesh.z_mesh is old_mesh:
                raise ValueError('No fresh active bed mesh. Stopping before purge.')
            m = mesh.z_mesh.get_mesh_params()
            if not (m['min_x'] <= 49 and m['max_x'] >= 235 and
                    m['min_y'] <= 105 and m['max_y'] >= 245):
                raise ValueError('Mesh does not cover this demo and tower. Check probe bounds.')
            self.mesh_step = 'done'
            gcmd.respond_info('X12 fresh mesh X%.2f..%.2f Y%.2f..%.2f' %
                              (m['min_x'],m['max_x'],m['min_y'],m['max_y']))
        except Exception as exc:
            raise gcmd.error('X12 mesh failed. ' + str(exc), action='cancel') from None

    def ready(self, gcmd):
        try:
            self.from_file(gcmd)
            if self.phase != 'setup' or self.mesh_step not in (None, 'done'):
                raise ValueError('The attended print did not finish setup and mesh.')
            self.head.wait_moves()
            native, _pos = self.axes()
            tools, attached = self.stock()
            if attached != 1:
                raise ValueError('The stock start must leave T1 mounted.')
            self.owner.manual.jog_limits(self.head, native, tools)
            self.owner.safe_y = {1: min(obj.y_idle_position for obj, _state in tools)}
            self.owner.seated = {}
            for bank, geometry in self.geometry.items():
                safe, seat = geometry['clear_y'], geometry['seat_y']
                if not native['axis_minimum'][1] <= safe < seat <= native['axis_maximum'][1]:
                    raise ValueError(f'Dock {bank} taught points are outside the verified XY envelope.')
                self.owner.safe_y[bank] = safe
                self.owner.seated[bank] = seat
            if self.stage_two and (self.owner.safe_y[2]!=198. or self.owner.safe_y[3]!=1. or
                    self.owner.seated[3]>=self.owner.seated[2] or native['axis_minimum'][1]>1.):
                raise ValueError('Expected D2 Y198, D3 Y1 and front D3 geometry.')
            self.latch.wait_carriage(None, self.reactor.monotonic(), self.check)
            self.link.call('verify_up', self.check)
            self.owner.begin_manual_session()
            self.started_marker = True
            self.owner.token = self.link.session
            self.owner.lift = 'UP'
            self.prime.take(1)
            self.active = 1
            self.log_frame(1)
            self.phase = 'printing'
            self.timer = self.reactor.register_timer(self.watch, self.reactor.monotonic() + .1)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError) as exc:
            self.fault_stop(exc)
            raise gcmd.error(str(exc), action='cancel') from None

    def lift_status(self, web_request):
        pending = self.link.pending if self.link is not None else None
        proof = {'ready': False, 'reason': self.fault, 'approach_version': APPROACH_VERSION,
                 'cancel_version': CANCEL_VERSION, 'prime_version': PRIME_VERSION}
        # Idle diagnostic only. The worker's position and queue checks stay live
        # below and do not depend on the diagnostic or on a saved geometry file.
        if pending is None and self.phase == 'idle':
            try:
                ys = [self.printer.lookup_object(extruder_name(t)).y_idle_position for t in range(1,5)]
                if all(math.isfinite(y) for y in ys):
                    proof['stock_clear_y'] = min(ys)
            except (KeyError, TypeError, AttributeError, ValueError):
                pass
        try:
            if pending is not None:
                proof.update(pending)
                proof['s2_job']=self.stage_two
                self.check()
                if pending['action'].startswith('X') or pending['action'] in ('UP','DOWN'):
                    now = self.reactor.monotonic()
                    native, position = self.axes()
                    bank = pending['dock']
                    limit=self.owner.safe_y[bank]
                    if pending['action'].startswith('X'):
                        action, expected, boundary, start = self.cross_guard
                        if (not self.overlap or self.owner.lift!='MOVING' or action!=pending['action']
                                or bank!=expected or any(abs(x-y)>.000001 for x,y in zip(position[:3],start))):
                            raise ValueError('Cross-dock stationary proof failed')
                        limit=min(limit,boundary)
                    if self.stage_two and (not all(math.isfinite(q) for q in (limit,self.stage_z))
                            or abs(position[2]-self.stage_z)>.001):
                        raise ValueError('Stage 2 clearance changed')
                    queued, estimated, empty = self.head.check_busy(now)
                    if (self.phase != 'exchange' or bank != self.owner.staged_dock
                            or not empty or not math.isfinite(queued) or not math.isfinite(estimated)
                            or queued > estimated or not self.owner.bed_clear(native, position[2])
                            or position[1] > limit + 1e-6):
                        raise ValueError('The verified stationary XY and Z dock clearance changed.')
                    proof['carriage_xy'] = list(position[:2])
                proof['ready'] = True
        except (ValueError, RuntimeError, TypeError, KeyError, AttributeError) as exc:
            proof['reason'] = str(exc)
        web_request.send(proof)

    def bench_limits(self,gcmd):
        gcmd.respond_info('X12 0.2.7 | PLA standby 130 / print 220 | one waiting head per PSU | paired AUX only | ceilings 100 mm/s, 5000 mm/s^2 | E command cap 30 mm/s')

    def bench_mark(self, gcmd):
        self.from_file(gcmd)
        if not self.bench_mode or self.phase!='printing' or self.index4>=len(self.route4):
            raise gcmd.error('Unexpected X12 timing marker')
        self.trace4={'route':'T%d>T%d'%self.route4[self.index4][:2],
                     'moves':[], 'host':[]}
        self.records4.append(self.trace4)
        self.tag4='wipe'

    def record_move4(self, move):
        r=self.trace4
        tag=self.tag4
        if r is None or tag is None or not hasattr(move,'timing_callbacks'):
            return
        # Only actually scheduled moves receive a timestamp, not mesh prechecks.
        def scheduled(end):
            duration=move.accel_t+move.cruise_t+move.decel_t
            r['moves'].append((tag,end-duration,end,*move.axes_d))
        move.timing_callbacks.append(scheduled)
        if tag=='resume' and move.axes_d[3]>0 and any(move.axes_d[:2]):
            # Mesh prechecks may run first. Stop only once the real move is scheduled.
            def done(end):
                if self.trace4 is r and self.tag4=='resume':
                    self.tag4=None
            move.timing_callbacks.append(done)

    def timed4(self, label, fn, *args):
        if not self.bench_mode or self.trace4 is None:
            return fn(*args)
        old=self.tag4
        self.tag4=label
        start=self.reactor.monotonic()
        try:
            return fn(*args)
        finally:
            self.trace4['host'].append((label,round(1000*(self.reactor.monotonic()-start),2)))
            self.tag4=old

    def summary4(self,r):
        m=r['moves']
        def first(k):
            return next(a for tag,a,b,*rest in m if tag==k)
        def last(k):
            return max(b for tag,a,b,*rest in m if tag==k)
        try:
            endwipe=last('wipe')
            outgoing=max(b for tag,a,b,x,y,z,e in m if tag=='wipe' and e>0 and (x or y))
            incoming=next(a for tag,a,b,x,y,z,e in m if tag=='resume' and e>0 and (x or y))
            depart=next(a for tag,a,b,x,y,z,e in m if a>=endwipe-.00001 and (x or y) and tag!='wipe')
            arrival=last('return')
            r['gaps_ms']=[(before[0]+'>'+after[0],round(1000*(after[1]-before[2]),2))
                for before,after in zip(m,m[1:]) if after[1]-before[2]>.001 and before[0]!='resume']
            return ('%s scheduled ms: tower %.0f, departure %.0f, retract+drop %.0f, return XY %.0f, heat call %.0f, raise+recover %.0f, extrusion gap %.0f' %
                (r['route'],1000*(arrival-endwipe),1000*(depart-endwipe),
                 1000*(last('drop')-first('drop')),1000*(arrival-first('return')),
                 dict(r['host'])['heat'],1000*(last('recover')-first('recover')),
                 1000*(incoming-outgoing)))
        except (ValueError,StopIteration,KeyError):
            return r['route']+' timing incomplete'

    def bench_timing(self,gcmd):
        if not self.records4:
            gcmd.respond_info('X12 0.2.7 loaded, no timing records')
        for r in self.records4:
            gcmd.respond_info(self.summary4(r))
            gcmd.respond_info('Scheduled gaps ms '+str(r.get('gaps_ms',[])))
            gcmd.respond_info('Host ms (nested): '+str(r['host']))

    def bench_swap(self,gcmd):
        self.from_file(gcmd)
        if self.phase!='printing' or not self.bench_mode or self.tag4!='wipe' or self.index4>=len(self.route4):
            raise gcmd.error('Unexpected X12 benchmark exchange')
        self.tool(gcmd,True)

    def check_heat4(self,t,strict):
        heater=self.frames[t][0].get_heater()
        now=self.reactor.monotonic()
        if t>=5:
            self.nozzle_health(t,now)
        s=heater.get_status(now)
        if (not heater.can_extrude or s['target']!=220 or not math.isfinite(s['temperature'])
                or (strict and abs(s['temperature']-220)>5)):
            raise ValueError('Expected hot PLA head T%d'%t)

    def drop4(self,target):
        old,new,x,y,layer=self.route4[self.index4]
        state,p=self.axes()
        f=self.gm.get_status()
        s=list(f['gcode_position'])
        self.audit7()
        if (self.active!=old or new!=target or self.waiting7.get(new>4)!=(new,220)
            or not self.stage_two or not self.drop7 or not self.overlap
            or self.owner.lift!='UP' or self.owner.active_dock is not None
            or self.head.get_extruder() is not self.frames[old][0]
            or not f['absolute_coordinates'] or f['absolute_extrude']
            or not all(math.isfinite(x) for x in s)
            or abs(self.gm.extrude_factor-1.)>1e-6 or abs(f['speed_factor']-1.)>.001
            or abs(s[0]-x)>.005 or abs(s[1]-y)>.005 or abs(s[2]-layer)>.001
            or abs(p[2]-s[2])>1. or any(abs(p[i]-f['position'][i])>1e-6 for i in (0,1,3))
            or self.printer.lookup_object('bed_mesh').z_mesh is None
            or not self.prime.enabled or self.prime.current!=old or self.prime.first or self.prime.debt>.001):
            raise ValueError('Unexpected tower entry, prime, temperature plan or attachment')
        self.check()
        self.check_heat4(old,False)
        if self.stock()[1]!=(old if old<5 else None):
            raise ValueError('Stock sensor disagreement before retract')
        self.timed4('entry_check',self.assert_aux,old if old>4 else None,True)
        clear=max(6.,p[2]+7.,s[2]+7.)
        if clear>state['axis_maximum'][2]:
            raise ValueError('Z travel unavailable')
        self.tag4='drop'
        self.pair4=(old,-10.,clear-p[2])
        try:
            self.head.manual_move([None,None,clear,p[3]-10.],15.)
            if self.pair4 is not None:
                raise ValueError('Retraction observer absent')
        finally:
            self.pair4=None
        self.timed4('queue_drain_including_drop',self.head.wait_moves)
        self.check()
        self.prime.verify(old)
        state,q=self.axes()
        if (abs(q[2]-clear)>.001 or not self.owner.bed_clear(state,q[2])
                or any(abs(q[i]-p[i])>.001 for i in (0,1)) or abs(q[3]-p[3]+10.)>.001):
            raise ValueError('Combined retract endpoint mismatch')
        if old<5:
            self.timed4('stock_off',self.tool_heat_off,old)
        s[3]-=10.
        self.tag4='approach'
        return s,clear

    def recover4(self,destination):
        self.check()
        t=self.active
        self.check_heat4(t,True)
        state,p=self.axes()
        if (self.phase!='printing' or self.owner.lift!='UP' or self.owner.active_dock is not None
                or self.head.get_extruder() is not self.frames[t][0]
                or self.stock()[1]!=(t if t<5 else None)
                or not self.owner.bed_clear(state,p[2]) or abs(p[2]-self.stage_z)>.001
                or any(abs(p[i]-destination[i])>.001 for i in (0,1))
                or not self.prime.first or self.prime.current!=t or abs(self.prime.debt-10.)>.001
                or self.printer.lookup_object('bed_mesh').z_mesh is None):
            raise ValueError('Unexpected tower recovery state')
        self.assert_aux(t if t>4 else None,pre=True)
        self.tag4='recover'
        # Mesh transform uses logical coordinates including the incoming tool offset.
        x,y,z=destination
        if not 5.5<p[2]-z<9.:
            raise ValueError('Unexpected remaining Z travel')
        self.gm.move_with_transform([x,y,z+5.,p[3]],15.)
        self.pair4=(t,10.,None)
        try:
            self.gm.move_with_transform([x,y,z,p[3]+10.],15.)
            if self.pair4 is not None or self.prime.first or self.prime.debt>.001:
                raise ValueError('Combined recovery not accounted')
        finally:
            self.pair4=None
        self.gm.reset_last_position()
        q=self.head.get_position()
        if (abs(q[3]-p[3]-10.)>.001 or abs(q[2]-self.route4[self.index4][4])>1. or
                abs(self.gm.get_status()['gcode_position'][2]-self.route4[self.index4][4])>.01):
            raise ValueError('Recovery endpoint mismatch')
        self.tag4='resume'
        self.index4+=1

    def latch_timing(self, gcmd):
        for row in self.timing[-12:]:
            gcmd.respond_info(row)
        if not self.timing:
            gcmd.respond_info('X12 timing 0.2.3 ready, no completed exchanges')

    def assert_aux(self, expected, pre=False):
        start = self.reactor.monotonic()
        self.check()
        fast = pre and self.stage_two and self.latch.stable_now(expected,start)
        if not fast:
            self.latch.wait_carriage(expected, start, self.check)
        if self.phase == 'exchange' and hasattr(self, 'samples'):
            if self.bench_mode and self.trace4 is not None:
                self.trace4['host'].append(('latch_cached' if fast else 'latch_fresh',round(1000*(self.reactor.monotonic()-start),2)))
            self.samples.append(('C' if fast else 'F')+str(round(1000*(self.reactor.monotonic()-start))))

    def parked_temp_off(self, tool):
        if tool not in self.targets:
            return
        selected = self.frames[tool][0]
        self.heaters.set_temperature(selected.get_heater(), 0., False)
        self.bench.armed_limits[tool - 1] = 0.
        self.bench._gate(tool - 1, 0.)
        self.bench._fan_test(tool - 1, False)
        del self.targets[tool]

    def tool_heat_off(self, tool):
        if tool >= 5:
            self.parked_temp_off(tool)
        else:
            self.heaters.set_temperature(self.frames[tool][0].get_heater(), 0., False)

    def bind(self, selected):
        self.head.flush_step_generation()
        selected.only_enable_current_extruder_vref_sw()
        self.head.set_extruder(selected, selected.last_position)
        self.gm._handle_activate_extruder()
        selected.active_binding_fan()

    def stage_aux_approach(self, gcmd, native, stock, tool, path):
        owner = self.owner
        if owner.lift != 'UP' or owner.active_dock is not None:
            raise gcmd.error('Both racks must be UP before staging the AUX approach.')
        bank = owner.staged_dock
        clear_y = owner.safe_y[bank]
        stock_safe_y = owner.safe_y[1]

        # Take X from the existing path's first waypoint. With a rearward
        # AUX Safe Y, lower farther forward and approach that waypoint in Y.
        direction = 1 if stock.grab_dir else -1
        _, x, _ = make_path(path, self.station_x[tool], owner.seated[bank], clear_y,
                            direction, stock.inser_buffer_dist, stock.horizontal_move_x,
                            stock.retract_x_dist, stage_at_clear_y=True)[0]
        y = min(clear_y, stock_safe_y)
        if not all(math.isfinite(v) for v in (x, y, stock_safe_y, clear_y)):
            raise gcmd.error('Invalid X12 approach coordinates.')
        # Withdraw straight from a rear approach before any lateral travel.
        owner.move_forward(gcmd, self.head, native, stock, stock_safe_y, 100)
        velocity, accel = self.head.get_max_velocity()
        if any(not math.isfinite(value) or value <= 0.
               for value in (velocity, accel, stock.fast_move_speed, stock.switch_accel)):
            raise gcmd.error('The carriage speed or acceleration is unavailable for staging.')
        speed = min(velocity, stock.fast_move_speed)
        owner.verify_path(gcmd, self.head, native, [(x, y, speed)])
        limit=min(accel,stock.switch_accel)
        change=not self.bench_mode or limit!=accel
        try:
            if change:
                self.timed4('stage_accel',self.head.set_accel,limit)
            self.head.manual_move([x, y], speed)
            if self.bench_mode and path=='PLACE':
                # Drop completion and AUX latch have already been checked.
                # Register heater lookahead against real XY travel before waiting.
                if tool!=self.active or tool<5 or tool not in self.targets:
                    raise ValueError('Unexpected outgoing AUX target')
                self.timed4('aux_off',self.tool_heat_off,tool)
            self.timed4('stage_wait',self.head.wait_moves)
        finally:
            if change:
                self.timed4('restore_accel',self.head.set_accel,accel)
        reached = self.head.get_position()[:2]
        if len(reached) != 2 or any(not math.isfinite(actual) or abs(actual - expected) > .001
                                    for actual, expected in zip(reached, (x, y))):
            raise gcmd.error('Carriage did not reach the AUX pre-alignment point.')

    def transfer(self, gcmd, tool, path):
        bank = bank_for(tool)
        native, pos = self.axes()
        stock_tools, attached = self.stock()
        path_tool, stock_name = stock_tools[(tool - 1) % 4][0], extruder_name(tool)
        self.owner.staged_dock = bank
        if bank == 1:
            self.timed4("forward", self.owner.move_forward, gcmd, self.head, native, path_tool, self.owner.safe_y[bank], 100)
            self.stock_switch = True
            try:
                self.timed4("stock_"+path, self.owner.stock_move, self.command_params('STOCK', PATH='PARK' if path == 'PLACE' else path,
                                                          PERCENT=100),
                                      self.head, native, path_tool, stock_name,
                                      None if attached is None else attached - 1, tool)
            finally:
                self.stock_switch = False
            return
        if attached is not None or not self.owner.bed_clear(native, pos[2]):
            raise ValueError('Park the stock head and verify bed clearance before moving the AUX rack.')
        self.assert_aux(tool if path == 'PLACE' else None, pre=True)
        self.stage_aux_approach(gcmd, native, path_tool, tool, path)
        self.head.wait_moves()
        self.check()
        logging.info('X12 approach %s: T%d %s D%d before DOWN, commanded X%.3f Y%.3f, stock Y%.3f AUX Y%.3f',
                     APPROACH_VERSION, tool, path, bank, *self.head.get_position()[:2],
                     self.owner.safe_y[1], self.owner.safe_y[bank])
        self.timed4('DOWN', self.link.call, 'DOWN', self.check, bank)
        self.owner.active_dock, self.owner.lift = bank, 'DOWN'
        command = self.command_params('AUX', PATH=path, PERCENT=100, X=self.station_x[tool])
        self.timed4("aux_"+path, self.owner.aux_move, command, self.head, native, path_tool)
        self.head.wait_moves()
        self.assert_aux(tool if path == 'PICK' else None)
        if path == 'PLACE':
            self.bind(self.printer.lookup_object('extruder'))
            self.parked_temp_off(tool)
        self.head.wait_moves()
        self.check()
        self.timed4('UP', self.link.call, 'UP', self.check, bank)
        self.owner.active_dock, self.owner.lift = None, 'UP'
        if path == 'PICK':
            self.bind(self.frames[tool][0])
            self.head.set_grab_complete(True)

    def command_params(self, name, **params):
        return self.gcode.create_gcode_command(name, '', {key: str(value) for key, value in params.items()})

    def log_frame(self, tool):
        if tool in self.logged_frames:
            return
        extruder = self.head.get_extruder()
        if extruder is not self.frames[tool][0]:
            raise ValueError(f'T{tool} does not match the selected print extruder.')
        status = self.gm.get_status()
        logging.info('X12 print frame T%d %s USB=%s saved=%s origin=%s base=%s', tool,
                     extruder.get_name(), USB_SLOTS.get(tool - 1, '-'),
                     tuple(round(value, 6) for value in self.frames[tool][1]),
                     tuple(round(value, 6) for value in status['homing_origin'][:3]),
                     tuple(round(value, 6) for value in self.gm.base_position[:3]))
        self.logged_frames.add(tool)

    def stage_status(self, gcmd):
        gcmd.respond_info('X12 Stage 2 0.2.0 | phase=%s | %s' % (self.phase,
           ('overlap=%s drop7=%s' % (self.overlap,self.drop7)) if self.armed and self.stage_two else 'no active Stage 2 exchange plan'))

    def cross_transfer(self, gcmd, source, target):
        o = self.owner
        a, b = bank_for(source), bank_for(target)
        if (not self.overlap or {a,b}!={2,3} or o.lift!='UP' or o.active_dock is not None
                or o.seated[3] > o.seated[2] or self.cross_guard is not None):
            raise ValueError('Invalid cross-dock entry')
        native, p = self.axes()
        stocks, attached = self.stock()
        if attached is not None or not o.bed_clear(native,p[2]) or abs(p[2]-self.stage_z)>.001:
            raise ValueError('Cross-dock requires stock parked and verified bed clearance')
        self.assert_aux(source, pre=True)
        o.staged_dock = a
        self.stage_aux_approach(gcmd,native,stocks[(source-1)%4][0],source,'PLACE')
        def lift(step, bank, limit, expected):
            self.head.wait_moves()
            self.check()
            self.assert_aux(expected,pre=self.bench_mode and step in ('TRANSFER','RAISE'))
            if self.stock()[1] is not None:
                raise ValueError('Unexpected stock attachment during cross-dock')
            _, pos = self.axes()
            if (o.staged_dock!=bank or pos[1]>limit+1e-6 or abs(pos[2]-self.stage_z)>.001
                    or (step=='LOWER' and (o.active_dock is not None or o.lift!='UP'))
                    or (step!='LOWER' and (o.active_dock!=bank or o.lift!='DOWN'))):
                raise ValueError('Cross-dock staging or lift state changed')
            action = 'X%d_%s' % (a, step)
            self.cross_guard = (action, bank, limit, tuple(pos[:3]))
            o.lift = 'MOVING'
            logging.info('X12 S2 %s T%d>T%d stationary xyz=%s',action,source,target,pos[:3])
            reply = self.timed4(action, self.link.call, action,self.check,bank)
            if reply.get('completed')!=action:
                raise ValueError('Cross-dock acknowledgement changed')
            self.cross_guard = None
            if step=='RAISE':
                o.active_dock, o.lift = None, 'UP'
            else:
                o.staged_dock = o.active_dock = a if step=='LOWER' else b
                o.lift = 'DOWN'

        def move(t, path, withdraw):
            self.check()
            self.assert_aux(t if path=='PLACE' else None, pre=True)
            current, pos = self.axes()
            if (o.lift!='DOWN' or o.active_dock!=bank_for(t) or o.staged_dock!=o.active_dock
                    or abs(pos[2]-self.stage_z)>.001 or not o.bed_clear(current,pos[2])):
                raise ValueError('Unexpected cross-dock AUX path state')
            cmd = self.command_params('AUX',PATH=path,PERCENT=100,X=self.station_x[t])
            self.timed4("aux_"+path, o.aux_move, cmd,self.head,current,stocks[(t-1)%4][0],withdraw)
            self.head.wait_moves()
            self.assert_aux(t if path=='PICK' else None)

        lift('LOWER',a,o.safe_y[a],source)
        move(source,'PLACE',1.)
        self.bind(self.printer.lookup_object('extruder'))
        self.parked_temp_off(source)
        self.timed4("park_write", self.prime.parked, source)
        self.timed4("take_write", self.prime.take, target)
        lift('TRANSFER',a,1.,None)
        move(target,'PICK',None)
        lift('RAISE',b,o.safe_y[b],target)
        self.bind(self.frames[target][0])
        self.head.set_grab_complete(True)

    def travel_status(self, gcmd):
        if self.stage_two and self.armed:
            return self.stage_status(gcmd)
        gcmd.respond_info('X12 Stage 1 v0.1.0 | serial | phase=%s | travel=%s | worker speed selected separately' %
                          (self.phase, 'stage1' if self.phase != 'idle' and self.stage_travel else 'baseline'))

    def travel_rates(self, stock):
        if not self.stage_travel:
            return 120., 10.
        if self.owner.lift != 'UP' or self.owner.active_dock is not None:
            raise ValueError('Stage 1 requires both racks UP.')
        v = self.head.get_max_velocity()[0]
        fast = stock.fast_move_speed
        z = getattr(self.head.get_kinematics(), 'max_z_velocity', None)
        if z is None:
            z = 10.
        if not all(math.isfinite(x) and x > 0 for x in (v, fast, z)):
            raise ValueError('Invalid Stage 1 travel limits.')
        return min(400. if self.bench_mode else 300., v, fast), min(15., z, v)

    def tool(self, gcmd, paired=False):
        try:
            self.from_file(gcmd)
            tool = gcmd.get_int('TOOL', minval=1, maxval=12)
            if self.phase != 'printing' or tool not in self.allowed:
                raise ValueError('The requested physical head is outside the active X12 print.')
            if not paired:
                self.head.wait_moves()
                if tool == self.active:
                    return
                if self.bench_mode:
                    raise ValueError('Expected paired benchmark swap')
                self.prime.verify(self.active)
            else:
                saved4,clear4=self.drop4(tool)
            self.samples = []
            exchange_start = self.reactor.monotonic()
            self.phase = 'exchange'
            self.owner.internal = True
            native, position = self.axes()
            frame = self.gm.get_status()
            if any(abs(frame['position'][i] - position[i]) > 1e-6 for i in range(2)):
                raise ValueError('The current XY coordinate transform needs review for the dock paths.')
            saved = saved4 if paired else frame['gcode_position']
            _tools, attached = self.stock()
            if attached != (self.active if self.active < 5 else None):
                raise ValueError('The mounted stock head changed before the toolchange.')
            self.assert_aux(self.active if self.active > 4 else None, pre=True)
            flow = self.gm.extrude_factor
            clear = max(CLEAR_Z, position[2] + RESTORE_LIFT)
            if self.stage_two:
                z=saved[2]
                if (not frame['absolute_coordinates'] or frame['absolute_extrude'] or
                        not math.isfinite(z) or min(abs(z-h) for h in (.25,.45,.65))>.001
                        or not 166.<=saved[0]<=235. or not 173.<=saved[1]<=245.
                        or (abs(position[2]-clear4)>.001 if paired else abs(position[2]-z)>1.)):
                    raise ValueError('Outside reviewed three-layer tower exchange')
                if self.drop7:
                    clear=clear4 if paired else max(6.,position[2]+7.,z+7.)
                self.stage_z=clear
                logging.info('X12 S2 T%d>T%d tower %.3f native %.3f clearance %.3f overlap %s',self.active,tool,z,position[2],clear,self.overlap)
            if clear > native['axis_maximum'][2]:
                raise ValueError('There is insufficient Z travel for the attended toolchange.')
            profile = _tools[(tool - 1) % 4][0]
            _, z_rate = self.travel_rates(profile)
            if not paired:
                self.head.manual_move([None, None, clear], z_rate)
                self.head.wait_moves()
            if self.stage_two:
                state, p=self.axes()
                if abs(p[2]-clear)>.001 or not self.owner.bed_clear(state,p[2]):
                    raise ValueError('Bed clearance not reached')
            if self.overlap and {bank_for(self.active),bank_for(tool)}=={2,3}:
                self.cross_transfer(gcmd,self.active,tool)
            else:
                self.transfer(gcmd, self.active, 'PLACE')
                if not paired or self.frames[self.active][0].get_heater().get_status(self.reactor.monotonic())['target']!=0:
                    self.tool_heat_off(self.active)
                self.timed4("park_write", self.prime.parked, self.active)
                self.timed4("take_write", self.prime.take, tool)
                self.transfer(gcmd, tool, 'PICK')
            self.timed4('verify_up', self.link.call, 'verify_up', self.check)
            apply_offset(self.gcode, self.gm, self.frames[tool][1])
            self.gm.extrude_factor = flow
            self.gm.reset_last_position()
            self.gm.base_position[3] = self.head.get_position()[3] - saved[3] * flow
            destination = [saved[i] + self.gm.base_position[i] for i in range(3)]
            xy_rate, return_z = self.travel_rates(profile)
            if self.stage_travel:
                self.check()
                native, actual = self.axes()
                if not self.owner.bed_clear(native, actual[2]) or self.head.get_extruder() is not self.frames[tool][0]:
                    raise ValueError('Stage 1 clearance or extruder mismatch after pickup.')
                logging.info('X12 Stage1 T%d return XY %.1f Z %.1f/%.1f mm/s, distance %.2f mm', tool,
                             xy_rate, z_rate, return_z, math.hypot(destination[0]-actual[0], destination[1]-actual[1]))
            self.owner.verify_path(gcmd, self.head, native, [(destination[0], destination[1], xy_rate)])
            if paired:
                self.tag4='return'
            self.head.manual_move(destination[:2], xy_rate)
            self.gm.reset_last_position()
            # Stage 2 leaves Z clear through the heat wait. Orca's absolute layer Z follows.
            if not self.stage_two:
                self.gm.move_with_transform([*destination, self.head.get_position()[3]], return_z)
            if paired:
                # Commit XY through a zero-speed endpoint. Queue Z behind it only
                # after normal thermal and latch checks, without draining to idle.
                end=self.timed4('schedule_return',self.head.get_last_move_time)
                self.check()
                if not self.trace4['moves'] or self.trace4['moves'][-1][0]!='return' or abs(self.trace4['moves'][-1][2]-end)>.001:
                    raise ValueError('Missing committed return move')
                now=self.reactor.monotonic()
                finish=now+max(0.,end-self.head.mcu.estimated_print_time(now))
            else:
                self.head.wait_moves()
                finish=self.reactor.monotonic()
            self.gm.reset_last_position()
            self.log_frame(tool)
            trace = 'X12 T%d>T%d %s %.0f ms latch ms %s' % (self.active, tool,
                'scheduled handler' if paired else 'handler',(finish-exchange_start)*1000, ','.join(self.samples))
            self.timing = (self.timing+[trace])[-40:]
            logging.info(trace)
            if paired and self.waiting7.pop(tool>4,None)!=(tool,220):
                raise ValueError('Missing reserved X12 pickup')
            self.active = tool
            if self.preheating == tool:
                self.preheating = None
            self.latch_poll = 0.
            self.phase = 'printing'
            if paired:
                self.owner.internal=False
                self.timed4('heat',self.heat,self.command_params('UX_DEMO_HEAT',TOOL=tool,TEMP=220,WAIT=1))
                self.recover4(destination)
        except Exception as exc:
            self.fault_stop(exc)
            raise gcmd.error(str(exc), action='cancel') from None
        finally:
            self.owner.internal = False

    def nozzle_health(self, tool, now, fan=True):
        heater = self.frames[tool][0].get_heater()
        mcu = heater.sensor.mcu_adc.get_mcu()
        age = mcu.estimated_print_time(now) - heater.last_temp_time
        if heater.last_temp_time <= 0. or not math.isfinite(age) or not -1. <= age <= 2.:
            raise ValueError(f'T{tool} thermistor feedback is stale.')
        if fan:
            rpm = self.printer.lookup_object(f'heater_fan u1dd_t{tool - 1}_nozzle_fan').get_status(now).get('rpm')
            if type(rpm) not in (int, float) or not math.isfinite(rpm) or rpm <= 0.:
                raise ValueError(f'T{tool} heatsink fan has no verified tachometer feedback.')

    def heat(self, gcmd):
        start = self.reactor.monotonic()
        result = self._heat_command(gcmd)
        if self.stage_travel and gcmd.get_int('WAIT', 0):
            logging.info('X12 Stage1 T%d heat command %.3f s', self.active, self.reactor.monotonic()-start)
        return result

    def audit7(self):
        # Check commanded targets against the plan before arming a new heater
        # or committing to a swap. Stock and AUX use different supplies.
        expected={self.active:220}
        for domain,(tool,temp) in self.waiting7.items():
            if domain!=(tool>4) or tool in expected or temp not in (130,220):
                raise ValueError('Invalid X12 waiting heater')
            expected[tool]=temp
        now=self.reactor.monotonic()
        for t,(ext,_) in self.frames.items():
            target=ext.get_heater().get_status(now)['target']
            if target!=expected.get(t,0) or (t>4 and self.targets.get(t,0)!=target):
                raise ValueError('Unexpected heater T%d target %s expected %s'%(t,target,expected.get(t,0)))

    def reserve7(self,gcmd,t,temp,wait):
        self.check()
        ahead=gcmd.get_int('AHEAD',1,minval=1,maxval=2)
        if self.cancelling or temp not in (130,220):
            raise ValueError('Unexpected X12 heat plan')
        if t==self.active:
            if temp!=220 or not wait or ahead!=1:
                raise ValueError('Active tool requires 220 C and heat wait')
            return
        self.audit7()
        i=self.index4
        if (wait or ahead not in (1,2) or i+ahead>len(self.route4)
                or self.route4[i][0]!=self.active or self.route4[i+ahead-1][1]!=t
                or (ahead==2 and (self.route4[i][1]>4)==(t>4))):
            raise ValueError('Out of sequence X12 preheat')
        current=self.waiting7.get(t>4)
        if current is not None and (current!=(t,130) or temp!=220):
            raise ValueError('Occupied X12 preheat slot')
        self.waiting7[t>4]=(t,temp)

    def _heat_command(self, gcmd):
        try:
            self.from_file(gcmd)
            tool = gcmd.get_int('TOOL', minval=1, maxval=12)
            temperature = gcmd.get_float('TEMP', minval=0, maxval=NOZZLE_MAX)
            wait = gcmd.get_int('WAIT', 0, minval=0, maxval=1)
            if self.phase != 'printing' or tool not in self.allowed or (wait and self.active != tool):
                raise ValueError('Only the mounted head can wait for temperature in the attended print.')
            heater = self.frames[tool][0].get_heater()
            if self.bench_mode:
                self.reserve7(gcmd,tool,temperature,wait)
                reading=heater.get_status(self.reactor.monotonic())
                logging.info('X12HEAT step=%d T%d start=%.1f target=%.0f wait=%d',
                             self.index4,tool,reading['temperature'],temperature,wait)
            if not temperature:
                self.tool_heat_off(tool)
                if self.preheating == tool:
                    self.preheating = None
                return
            if not self.bench_mode and tool != self.active:
                if self.preheating is not None and self.preheating not in (self.active, tool):
                    self.tool_heat_off(self.preheating)
                self.preheating = tool
            if tool < 5:
                self.heaters.set_temperature(heater, temperature, bool(wait))
                return
            standby = self.bench_mode and tool!=self.active and not wait and temperature==130
            if (temperature>min(NOZZLE_MAX,self.bench.heat_limit,heater.max_temp)
                    or (not standby and temperature<heater.min_extrude_temp)):
                raise ValueError(f'T{tool} temperature is outside the attended PLA range.')
            for other in tuple(self.targets):
                if other != self.active and other != tool:
                    if self.bench_mode:
                        raise ValueError('Unexpected additional AUX heater')
                    self.parked_temp_off(other)
            now = self.reactor.monotonic()
            self.nozzle_health(tool, now, fan=False)
            self.bench._fan_test(tool - 1, True)
            if tool not in self.targets:
                deadline = now + 8.
                while True:
                    self.check()
                    now = self.reactor.monotonic()
                    try:
                        self.nozzle_health(tool, now)
                        break
                    except ValueError:
                        if now >= deadline:
                            raise
                        self.reactor.pause(now + .1)
                self.bench.armed_limits[tool - 1] = NOZZLE_MAX
                self.bench._gate(tool - 1, 1.)
            self.targets[tool] = temperature
            self.aux_authorization = tool - 1, temperature
            try:
                self.heaters.set_temperature(heater, temperature, False)
            finally:
                self.aux_authorization = None
            if wait:
                deadline = self.reactor.monotonic() + 180.
                while True:
                    self.check()
                    now = self.reactor.monotonic()
                    self.nozzle_health(tool, now)
                    reading = heater.get_status(now)
                    if reading['target'] != temperature:
                        raise ValueError(f'T{tool} target changed during the heat wait.')
                    if abs(reading['temperature'] - temperature) <= 5. and heater.can_extrude:
                        return
                    if now >= deadline:
                        raise ValueError(f'T{tool} did not reach its active print temperature.')
                    self.reactor.pause(now + .1)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError) as exc:
            self.fault_stop(exc)
            raise gcmd.error(str(exc), action='cancel') from None

    def watch(self, now):
        if self.phase not in ('printing', 'exchange'):
            return self.reactor.NEVER
        try:
            self.check()
            if not self.link.peer_alive():
                raise ValueError('The attended dock worker disconnected.')
            for tool in tuple(self.targets):
                self.nozzle_health(tool, now)
            if self.phase == 'printing' and now >= self.latch_poll:
                snapshot = self.latch.carriage_snapshot(now)
                expected = self.active if self.active > 4 else None
                if any(snapshot.get(tool, ('unavailable', ()))[0] !=
                       ('mounted' if tool == expected else 'released') for tool in range(5, 13)):
                    raise ValueError('Carriage latch feedback changed during the attended print.')
                self.latch_poll = now + .2
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError) as exc:
            self.fault_stop(exc)
            return self.reactor.NEVER
        return now + .15

    def finish(self, gcmd):
        try:
            self.from_file(gcmd)
            if self.phase != 'printing' or self.active != 1:
                raise ValueError('The attended print must finish on verified stock T1.')
            self.head.wait_moves()
            self.assert_aux(None)
            for tool in self.allowed - {1}:
                self.tool_heat_off(tool)
            if self.bench_mode and self.index4!=len(self.route4):
                raise ValueError('Incomplete benchmark')
            if self.bench_mode and self.waiting7:
                raise ValueError('Unconsumed X12 preheat')
            self.link.call('finish', self.check)
            self.prime.end_due = True
            self.phase = 'complete'
            self.shutdown()
            self.owner.finish_manual_session()
            self.owner.reset()
            self.started_marker = False
            self.phase = 'idle'
            self.trace4=self.tag4=None
            for r in self.records4:
                summary=self.summary4(r)
                logging.info('X12BENCH %s',json.dumps(r))
                logging.info('X12RESULT %s',summary)
                logging.info('X12GAPS %s %s',r['route'],r.get('gaps_ms',[]))
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError) as exc:
            self.fault_stop(exc)
            raise gcmd.error(str(exc), action='cancel') from None


# Prime10 v0.1.2. Records commanded distances only, in mm of filament.
import os
import tempfile
from pathlib import Path

class Prime10:
    def __init__(self, demo):
        self.demo = demo
        self.printer = demo.printer
        self.path = Path('/home/lava/printer_data/.u1x12-prime10.json')
        self.signature = ['prime10-v1', sorted(USB_SLOTS.items())]
        self.signature = json.loads(json.dumps(self.signature))
        self.known = set()
        self.pending = set()
        self.feed = {}
        self.short = None
        self.current = None
        self.end_due = False
        self.debt = 0.
        self.first = False
        self.blocked = None
        self.enabled = False
        self.setup_changed = set()
        # Klipper accepts digits only at the end of a command name.
        # PRIME10 and X12_PRIME10 are parameter keys, which are parsed separately.
        demo.gcode.register_command('UX_PRIME_STATUS', self.status,
                                    desc='Display Prime10 filament park records')
        demo.gcode.register_command('UX_PRIME_FORGET', self.forget)
        demo.gcode.register_command('UX_PRIME_END', self.end)
        self.printer.register_event_handler('klippy:ready', self.connect)

    def connect(self):
        service = self.printer.lookup_object('u1x12_filament', None)
        if service is not None:
            service.reprime_ledger = self
        try:
            if self.path.is_file():
                data = json.loads(self.path.read_text())
                if data['id'] == self.signature and isinstance(data['tools'], list) and all(
                        type(t) is int and 1 <= t <= 12 for t in data['tools']):
                    self.known = set(data['tools'])
        except (OSError, KeyError, TypeError, ValueError):
            logging.warning('Prime10 state unreadable. Treating all tools as unknown.')
        for t in range(1,13):
            obj = self.printer.lookup_object(extruder_name(t), None)
            if obj is None:
                self.blocked = 'Missing ' + extruder_name(t)
                continue
            original = obj.check_move
            def checked(move, orig=original, tool=t, head=obj):
                result = self.checked5(head,tool,move,orig)
                self.observe(tool, move)
                return result
            obj.check_move = checked

    def write(self):
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', dir=str(self.path.parent),
                    prefix='.prime10-', delete=False) as stream:
                tmp = stream.name
                json.dump({'id':self.signature, 'tools':sorted(self.known)}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, str(self.path))
            fd = os.open(str(self.path.parent), os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as err:
            self.blocked = 'Park record write failed. Reconcile before use. ' + str(err)
            raise self.printer.command_error(self.blocked)
        finally:
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)

    def discard(self, t):
        self.pending.discard(t)
        if t in self.known:
            self.known.remove(t)
            self.write()

    def idle(self, gcmd):
        if self.short is not None or self.demo.phase != 'idle' or self.demo.owner.token is not None or self.demo.owner.calibration is not None:
            raise gcmd.error('Finish the X12 service first.')
        if self.printer.lookup_object('print_stats').get_status(self.demo.reactor.monotonic())['state'] not in ('standby','complete','cancelled'):
            raise gcmd.error('Wait for an idle printer.')
        self.printer.lookup_object('toolhead').wait_moves()
        if self.printer.is_shutdown() or self.blocked:
            raise gcmd.error(self.blocked or 'Printer shutdown')

    def forget(self, gcmd):
        self.idle(gcmd)
        t = gcmd.get_int('TOOL', minval=1, maxval=12)
        self.feed.pop(t, None)
        self.discard(t)
        self.status(gcmd)

    def status(self, gcmd):
        self.idle(gcmd)
        if gcmd.get_int('CONFIRM', 0, minval=0, maxval=1):
            # Only observed full flushes followed by an actual -10 E move qualify.
            self.known.update(self.pending)
            self.write()
            self.pending.clear()
        def fmt(tools):
            return ','.join('T%d'%t for t in sorted(tools)) or 'none'
        gcmd.respond_info('Prime10 0.1.2 | approach 0.1.1 | known: %s | load awaiting confirmation: %s | unknown: %s' % (
            fmt(self.known),fmt(self.pending),fmt(set(range(1,13))-self.known-self.pending)))

    def short_begin(self, t):
        if self.short is not None or self.enabled or self.blocked or self.demo.phase != 'idle' or self.end_due:
            raise self.printer.command_error('Finish the existing Prime10 operation first.')
        if self.printer.lookup_object('print_stats').get_status(self.demo.reactor.monotonic())['state'] not in ('standby','complete','cancelled'):
            raise self.printer.command_error('Re-prime requires an idle printer.')
        self.discard(t)
        self.feed.pop(t, None)
        self.short = [t, 0., 0.]

    def short_end(self, t, success, parked=True):
        trace, self.short = self.short, None
        self.feed.pop(t, None)
        self.pending.discard(t)
        if success:
            if (not trace or trace[0] != t or abs(trace[1]-25.) > .001 or abs(trace[2]-10.) > .001
                    or self.printer.is_shutdown() or self.blocked or self.demo.phase != 'idle'):
                raise self.printer.command_error('Re-prime distances unverified for T%d.' % t)
            if parked:
                self.pending.add(t)

    def checked5(self,head,t,move,orig):
        # The stock check bakes limits into Move synchronously. Never retain
        # elevated limits while waiting for a reactor event or another move.
        d=self.demo
        if t<5 or not d.bench_mode or d.pair4 is None:
            return orig(move)
        x,y,z,e=move.axes_d
        if (d.phase!='printing' or d.cancelling or d.active!=t or d.pair4[0]!=t
                or head is not d.head.get_extruder() or x or y or not math.isfinite(z)
                or not math.isfinite(e) or abs(e-d.pair4[1])>.00001
                or not ((e<0 and 6.999<=z<=8.001) or (e>0 and -6.<=z<=-4.))
                or (head.max_e_velocity,head.max_e_accel,head.max_e_dist)!=(10.,500.,50.)):
            raise self.printer.command_error('X12 unexpected AUX paired motion or limits')
        prior=head.max_e_velocity,head.max_e_accel
        try:
            head.max_e_velocity,head.max_e_accel=100.,5000.
            return orig(move)
        finally:
            head.max_e_velocity,head.max_e_accel=prior

    def observe(self, t, move):
        e = move.axes_d[3]
        if not e:
            return
        pure = not any(move.axes_d[:3])
        if self.short is not None:
            trace = self.short
            if (t != trace[0] or not pure or self.enabled or self.demo.phase != 'idle'
                    or (e > 0 and (trace[2] or trace[1]+e > 25.001))
                    or (e < 0 and (abs(trace[1]-25.) > .001 or trace[2]-e > 10.001))):
                raise self.printer.command_error('Unexpected extrusion during re-prime.')
            trace[1 if e > 0 else 2] += abs(e)
            return
        if self.enabled and self.end_due and (t != 1 or not pure or e >= 0 or abs(self.debt-e-10.) > .001):
            # An unload or other end action supersedes the expected park.
            # Let native cleanup continue and leave that position unknown.
            self.clear()
        if self.enabled and self.current is not None and not self.demo.cancelling:
            if t != self.current or abs(self.demo.gm.extrude_factor-1.) > .00001:
                raise self.printer.command_error('Prime10 tool or extrusion multiplier changed.')
            if self.demo.pair4 is not None:
                head,amount,dz=self.demo.pair4
                z=move.axes_d[2]
                if (not self.demo.bench_mode or self.demo.phase!='printing' or head!=t
                        or any(move.axes_d[:2]) or not math.isfinite(e) or abs(e-amount)>.00001
                        or not math.isfinite(z) or abs(amount)!=10.
                        or (e<0 and (self.first or self.debt>.001 or not 6.999<=z<=8.001 or abs(z-dz)>.001))
                        or (e>0 and (not self.first or abs(self.debt-10.)>.001 or not -6.<=z<=-4.))):
                    raise self.printer.command_error('Prime10 unexpected paired travel')
                move.limit_speed(abs(z)*3.,move.accel)
                self.demo.pair4=None
                self.debt=10. if e<0 else 0.
                self.first=False
                return
            if self.first and (not pure or abs(e-10.) > .001):
                raise self.printer.command_error('Prime10 expected one 10 mm recovery on T%d.' % t)
            if e > 0 and pure and e > self.debt+.001:
                raise self.printer.command_error('Prime10 excess recovery on T%d.' % t)
            if e > 0 and not pure and self.debt > .001:
                raise self.printer.command_error('Prime10 incomplete recovery on T%d.' % t)
            self.debt = max(0., self.debt-e)
            self.first = False
            return
        self.discard(t)
        if self.demo.phase == 'setup':
            self.setup_changed.add(t)
        if (self.demo.phase != 'idle' or not pure or
                self.printer.lookup_object('print_stats').get_status(self.demo.reactor.monotonic())['state']
                not in ('standby','complete','cancelled')):
            self.feed.pop(t,None)
            return
        if e > 0:
            self.feed[t] = self.feed.get(t,0.) + e
        else:
            amount = self.feed.pop(t,0.)
            if abs(e+10.) < .001 and amount >= 79.999:
                self.pending.add(t)

    def begin(self, tools):
        if self.short is not None:
            raise ValueError('Re-prime is active.')
        self.clear()
        if self.blocked:
            raise ValueError(self.blocked)
        missing = set(tools)-self.known
        if missing:
            raise ValueError('Prime10 unknown park. Check UX_PRIME_STATUS. Tools '+str(sorted(missing)))
        self.setup_changed.clear()
        self.feed.clear()
        self.enabled = True

    def take(self, t):
        if t not in self.known or self.setup_changed:
            raise ValueError('Prime10 baseline changed during startup or pickup. Check load and flow calibration.')
        self.discard(t)
        self.current, self.first, self.debt = t, True, 10.

    def verify(self,t):
        if self.current != t or self.first or abs(self.debt-10.) > .001:
            raise ValueError('Prime10 expected a total 10 mm retract before parking T%d.'%t)

    def parked(self,t):
        self.verify(t)
        self.current = None
        self.known.add(t)
        self.write()

    def clear(self):
        self.current = None
        self.enabled = self.end_due = False

    def end(self,gcmd):
        if not self.end_due or self.current != 1 or self.demo.phase != 'idle':
            raise gcmd.error('Unexpected Prime10 end.')
        self.demo.head.wait_moves()
        if self.printer.is_shutdown():
            raise gcmd.error('Prime10 final park unconfirmed.')
        try:
            self.parked(1)
        except ValueError as exc:
            raise gcmd.error(str(exc))
        finally:
            self.clear()
