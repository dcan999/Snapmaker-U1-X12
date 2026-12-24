# Manual filament queues using the U1's native routines and thermal profiles.
# SPDX-License-Identifier: GPL-3.0-or-later
import copy
import json
import logging
import math
import os
from pathlib import Path
import re
import tempfile

VERSION = '0.1.2'
ACTIVE = ('running',)
TOKEN = re.compile(r'^[0-9a-f]{32}$')
PROFILE_KEYS = {'vendor', 'material', 'subtype', 'rgba', 'load_temp', 'unload_temp', 'soft'}


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


class Cancelled(Exception):
    pass


class U1X12Filament:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        clear_mm = config.getfloat('transition_clear_mm', 70., minval=10., maxval=200.)
        self.clear_mm = [config.getfloat('transition_clear_mm_t%d' % t, clear_mm, minval=10., maxval=200.) for t in range(4)]
        self.cooling_max_mm = config.getfloat('cooling_max_mm', 240., minval=10., maxval=400.)
        self.cooling_timeout = config.getfloat('cooling_timeout', 180., minval=10., maxval=600.)
        self.transition_scope = None
        self.reprime_ledger = None
        self.path = Path(self.printer.get_snapmaker_config_dir())/'u1x12_loaded_filament.json'
        self.history = {'schema': 1, 'heads': {}}
        self.history_error = None
        self.feeds = {}
        self.job = {'id': None, 'phase': 'idle', 'error': None, 'items': [], 'index': 0}
        self.cancel_requested = False
        self.control_requests = set()
        self.external_sessions = {}
        self.ready = False
        self.gcode.register_command('UX_FILAMENT_QUEUE', self.cmd_QUEUE)
        self.gcode.register_command('UX_FILAMENT_CONTROL', self.cmd_CONTROL)
        self.gcode.register_command('UX_FILAMENT_TRANSITION', self.cmd_TRANSITION)
        self.printer.lookup_object('webhooks').register_endpoint('u1x12_filament/cancel', self.web_cancel)
        self.printer.register_event_handler('klippy:ready', self._ready)
        self.printer.register_event_handler('klippy:shutdown', self._shutdown)

    def _ready(self):
        for _, feed in self.printer.lookup_objects('filament_feed'):
            for channel, tool in enumerate(feed.filament_ch):
                if tool in self.feeds:
                    self.history_error = 'Duplicate native feeder mapping'
                    return
                self.feeds[tool] = (feed, channel)
            original = getattr(feed, '_do_feed', None)
            if callable(original):
                feed._do_feed = self._observer(feed, original)
        try:
            self._read_history()
            self.ready = True
            self._seed()
        except Exception as exc:
            # This feature must never make otherwise usable stock printing fail
            # to start because its own history file is unreadable.
            self.history_error = 'Filament history unavailable: ' + str(exc)
            logging.exception('U1-X12 filament history initialization failed')

    def _shutdown(self):
        self.cancel_requested = True
        if self.job['phase'] in ACTIVE:
            self.job.update(phase='failed', error='Klipper shut down; inspect the current head before retrying')

    def _profile_valid(self, value):
        return (isinstance(value, dict) and set(value) == PROFILE_KEYS
                and all(isinstance(value[k], str) and 0 < len(value[k]) <= 128 for k in ('vendor', 'material', 'subtype'))
                and re.fullmatch(r'[0-9A-F]{8}', value['rgba'] or '') is not None
                and all(number(value[k]) and 1 <= value[k] <= 300 for k in ('load_temp', 'unload_temp'))
                and type(value['soft']) is bool)

    def _read_history(self):
        if not os.path.lexists(self.path):
            return
        if self.path.is_symlink() or not self.path.is_file() or self.path.stat().st_size > 131072:
            raise ValueError('Unexpected history file')
        data = json.loads(self.path.read_text())
        if not isinstance(data, dict) or set(data) != {'schema', 'heads'} or data['schema'] != 1 or not isinstance(data['heads'], dict):
            raise ValueError('Unknown history schema')
        if len(data['heads']) > 128:
            raise ValueError('Too many history records')
        for key, item in data['heads'].items():
            if not isinstance(key, str) or not key.startswith('usb:') or len(key) > 200:
                raise ValueError('Invalid head identity')
            if (not isinstance(item, dict) or set(item) != {'state', 'loaded', 'residue', 'source', 'slot'}
                    or item['state'] not in ('loaded', 'empty', 'uncertain')
                    or type(item['slot']) is not int or not 0 <= item['slot'] < 4
                    or not isinstance(item['source'], str) or len(item['source']) > 100
                    or not isinstance(item['residue'], list) or len(item['residue']) > 16
                    or any(not self._profile_valid(p) for p in item['residue'])
                    or (item['state'] == 'loaded' and item['loaded'] is None)
                    or (item['state'] == 'empty' and item['loaded'] is not None)
                    or (item['loaded'] is not None and not self._profile_valid(item['loaded']))):
                raise ValueError('Invalid loaded-material record')
        self.history = data

    def _save(self):
        raw = (json.dumps(self.history, indent=2, sort_keys=True)+'\n').encode()
        if len(raw) > 131072:
            raise ValueError('Filament history is too large')
        fd, temporary = tempfile.mkstemp(prefix='.u1x12-loaded-', dir=str(self.path.parent))
        try:
            with os.fdopen(fd, 'wb') as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(raw); stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, str(self.path))
            parent = os.open(str(self.path.parent), os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        finally:
            if os.path.lexists(temporary):
                os.unlink(temporary)

    def _extruder(self, tool):
        return self.printer.lookup_object('extruder' + (str(tool) if tool else ''))

    def _identity(self, tool):
        mcu = self._extruder(tool).extruder_stepper.stepper.get_mcu()
        port = Path(mcu._serialport).resolve(strict=True)
        device = (Path('/sys/class/tty')/port.name/'device').resolve(strict=True)
        for parent in (device,) + tuple(device.parents):
            serial = parent/'serial'
            if serial.is_file():
                value = serial.read_text().strip()
                if re.fullmatch(r'[A-Za-z0-9_-]{4,128}', value):
                    return 'usb:' + value
        raise ValueError('Cannot identify physical toolhead T%d' % (tool + 1))

    def _sensor(self, tool):
        sensor = self.printer.lookup_object('filament_motion_sensor e%d_filament' % tool, None)
        if sensor is None:
            return None
        data = sensor.get_status(self.reactor.monotonic())
        if data.get('enabled') is not True or type(data.get('filament_detected')) is not bool:
            return None
        return data['filament_detected']

    def _assigned(self, tool, data=None):
        if data is None:
            data = self.printer.lookup_object('print_task_config').get_status(self.reactor.monotonic())
        fields = ('filament_vendor', 'filament_type', 'filament_sub_type', 'filament_color_rgba')
        vendor, material, subtype, color = (data[field][tool] for field in fields)
        if (any(not isinstance(s, str) or not s or s.upper() == 'NONE' for s in (vendor, material, subtype))
                or not isinstance(color, str) or not re.fullmatch(r'[0-9A-Fa-f]{8}', color)):
            raise ValueError('Select material and color for T%d' % (tool + 1))
        extruder = self._extruder(tool)
        params = self.printer.lookup_object('filament_parameters').get_filament_parameters(
            vendor, material, subtype, extruder.nozzle_diameter, extruder.nozzle_volume_type)
        result = dict(vendor=vendor, material=material, subtype=subtype, rgba=color.upper(),
                      load_temp=params.get('load_temp'), unload_temp=params.get('unload_temp'), soft=params.get('is_soft'))
        if not self._profile_valid(result):
            raise ValueError('Native filament temperatures are unavailable for T%d' % (tool + 1))
        return result

    def _external_profile(self, tool):
        try:
            return self._assigned(tool)
        except (KeyError, ValueError):
            backup = getattr(self.printer.lookup_object('print_task_config'), 'filament_info_backup', None)
            if not isinstance(backup, dict):
                raise
            return self._assigned(tool, backup)

    def _external_item(self, tool):
        identity, profile = self._identity(tool), self._external_profile(tool)
        entry = self.history['heads'].get(identity, {})
        candidates = copy.deepcopy(entry.get('residue', []))
        old = copy.deepcopy(entry.get('loaded'))
        if old is not None and old not in candidates:
            candidates.append(old)
        return dict(tool_id=tool, identity=identity, profile=profile, loaded=old,
                    candidates=candidates or [copy.deepcopy(profile)], extruded=False)

    def _observer(self, feed, original):
        def observed(channel, action=None, stage=None, auto_mode=None):
            if self.job['phase'] in ACTIVE or action not in ('manual_feed', 'unload'):
                return original(channel, action, stage, auto_mode)
            tool = feed.filament_ch[channel]
            if tool not in range(4):
                return original(channel, action, stage, auto_mode)
            item = self.external_sessions.get(tool)
            try:
                if action == 'manual_feed' and stage == 'prepare':
                    # Stock prepares before insertion; metadata may arrive later.
                    self.external_sessions.pop(tool, None)
                    try: self.external_sessions[tool] = self._external_item(tool)
                    except (KeyError, ValueError): pass
                elif action == 'manual_feed' and stage in ('extrude', 'flush'):
                    item = item or self._external_item(tool)
                    self.external_sessions[tool] = item
                    self._mark_uncertain(item, 'load')
                elif action == 'unload' and stage != 'cancel':
                    item = item or self._external_item(tool)
                    self.external_sessions[tool] = item
                    self._mark_uncertain(item, 'unload')
            except Exception as exc:
                self.history_error = 'Unable to track native filament operation: ' + str(exc)
                logging.exception('Native filament history observation failed')
            try:
                result = original(channel, action, stage, auto_mode)
            except BaseException:
                self.external_sessions.pop(tool, None)
                raise
            try:
                item = self.external_sessions.get(tool)
                if action == 'manual_feed' and stage in ('extrude', 'flush') and item is not None:
                    item['extruded'] = True
                elif action == 'manual_feed' and stage == 'finish':
                    if item is not None and item['extruded'] and self._sensor(tool) is True:
                        self._commit(item, 'load')
                    self.external_sessions.pop(tool, None)
                elif action == 'manual_feed' and stage == 'cancel':
                    self.external_sessions.pop(tool, None)
                elif action == 'unload' and stage in (None, 'doing'):
                    if item is not None and feed.channel_state[channel] == 'unload_finish':
                        self._commit(item, 'unload')
                    self.external_sessions.pop(tool, None)
            except Exception as exc:
                self.history_error = 'Unable to save native filament history: ' + str(exc)
                logging.exception('Native filament history completion failed')
            return result
        return observed

    def _seed(self):
        changed = False
        for tool in range(4):
            detected = self._sensor(tool)
            if detected is None:
                continue
            try:
                identity = self._identity(tool)
                if identity in self.history['heads']:
                    continue
                profile = self._assigned(tool) if detected else None
            except (KeyError, ValueError, OSError, AttributeError):
                continue
            self.history['heads'][identity] = dict(state='loaded' if detected else 'empty', loaded=profile,
                residue=[copy.deepcopy(profile)] if detected else [],
                source='initial_assignment' if detected else 'initial_empty_sensor', slot=tool)
            changed = True
        if changed:
            self._save()

    def _load_state(self, tool, identity=None):
        if tool not in range(4) or self._sensor(tool) is None:
            return 'unknown'
        identity = identity or self._identity(tool)
        entry = self.history['heads'].get(identity, {})
        # Inserting filament does not mean a load routine has completed.
        # An interrupted load must be unloaded before starting a fresh load.
        return 'loaded' if entry.get('state') in ('loaded', 'uncertain') else 'unloaded'

    def _idle(self):
        if not self.ready or self.history_error:
            raise ValueError(self.history_error or 'Filament service is starting')
        now = self.reactor.monotonic()
        if self.printer.lookup_object('webhooks').get_status(now)['state'] != 'ready':
            raise ValueError('Klipper is not ready')
        if self.printer.lookup_object('print_stats').get_status(now)['state'] not in ('standby', 'complete', 'cancelled', 'error'):
            raise ValueError('Wait for printing or a paused job to finish')
        if self.printer.lookup_object('pause_resume').get_status(now)['is_paused'] is not False:
            raise ValueError('Finish the paused print first')
        if self.printer.lookup_object('virtual_sdcard').get_status(now)['is_active'] is not False:
            raise ValueError('A print is active')
        machine = self.printer.lookup_object('machine_state_manager').get_status(now)
        if int(machine['main_state']) != 0 or int(machine['action_code']) != 0:
            raise ValueError('Wait for the current printer operation to finish')
        preview = self.printer.lookup_object('u1x8_adock_preview', None)
        if preview is not None:
            state = preview.get_status(now)
            if state.get('fixture_mode') == 'fixed_down' or state.get('armed') or state.get('simulated_tool') is not None:
                raise ValueError('Stock filament handling requires the raised or removed AUX fixture')
        active = self.printer.lookup_object('toolhead').get_extruder()
        if active.extruder_index not in range(4):
            raise ValueError('Return to a stock extruder before native filament handling')

    def _plan(self, tool, action):
        if tool not in range(4):
            raise ValueError('AUX pickup and head filament sensors are not qualified')
        if tool not in self.feeds:
            raise ValueError('Native manual-loading channel is unavailable')
        if self._sensor(tool) is not True:
            raise ValueError('Insert filament into the T%d head sensor' % (tool + 1))
        profile, identity = self._assigned(tool), self._identity(tool)
        load_state = self._load_state(tool, identity)
        if action == 'load' and load_state != 'unloaded':
            raise ValueError('T%d is already loaded; unload it first' % (tool + 1))
        if action == 'unload' and load_state != 'loaded':
            raise ValueError('T%d is unloaded; select Load' % (tool + 1))
        entry = self.history['heads'].get(identity, {})
        old = entry.get('loaded')
        candidates = list(entry.get('residue', []))
        if old is not None and old not in candidates:
            candidates.append(old)
        if action == 'reprime':
            if (load_state != 'loaded' or entry.get('state') != 'loaded' or entry.get('slot') != tool
                    or entry.get('source') != 'manual_load' or tool in self.external_sessions):
                raise ValueError('T%d needs a completed load with the same head' % (tool+1))
            if not old or any(old[k] != profile[k] for k in PROFILE_KEYS if k != 'rgba'):
                raise ValueError('T%d material profile changed. Use Unload and Load.' % (tool+1))
            if profile['soft'] or self._extruder(tool).nozzle_diameter != 0.4:
                raise ValueError('Re-prime requires rigid filament and a 0.4 mm nozzle')
            if self.reprime_ledger is None or self.reprime_ledger.blocked:
                raise ValueError('Prime10 unavailable')
            target, soft = profile['load_temp'], False
        elif action == 'load':
            target = max([profile['load_temp']] + [p['unload_temp'] for p in candidates])
            soft = profile['soft']
        else:
            candidates = candidates or [profile]
            target = max(p['unload_temp'] for p in candidates)
            soft = any(p['soft'] for p in candidates)
        heater = self._extruder(tool).get_heater()
        if not number(target) or target > min(300., heater.max_temp):
            raise ValueError('Required filament temperature exceeds the head limit')
        return dict(tool_id=tool, identity=identity, profile=copy.deepcopy(profile), reprime=action=="reprime",
                    loaded=copy.deepcopy(old), candidates=copy.deepcopy(candidates), target=float(target),
                    soft=soft, state='pending', error=None,
                    transition=action == 'load' and target > profile['load_temp'], clear_mm=self.clear_mm[tool])

    def _mark_uncertain(self, item, action=None):
        action = action or self.job['action']
        profiles = list(item['candidates'])
        if action == 'load' and item['profile'] not in profiles:
            profiles.append(item['profile'])
        if len(profiles) > 16:
            raise ValueError('Too many unfinished material changes; complete the current material change first')
        self.history['heads'][item['identity']] = dict(state='uncertain', loaded=item['loaded'],
            residue=profiles, source='incomplete_' + action, slot=item['tool_id'])
        self._save()  # Persist before heating, extrusion or tool motion.

    def _commit(self, item, action=None):
        action = action or self.job['action']
        loading = action == 'load'
        profile = copy.deepcopy(item['profile']) if loading else None
        self.history['heads'][item['identity']] = dict(state='loaded' if loading else 'empty',
            loaded=profile, residue=[copy.deepcopy(profile)] if loading else copy.deepcopy(item['candidates']),
            source='manual_' + action, slot=item['tool_id'])
        self._save()
        item.update(state='complete', error=None)

    def _checkpoint(self, item):
        if self.cancel_requested:
            raise Cancelled()
        if self._identity(item['tool_id']) != item['identity']:
            raise ValueError('Physical toolhead changed; queue stopped')

    def _transition_template(self, item, stage):
        if item.get('reprime') and stage in ('extrude','flush'):
            name, old, new = (('INNER_MANUAL_FEED_STAGE_EXTRUDE','G1 E70 F{speed}','G1 E10 F{speed}')
                              if stage == 'extrude' else ('INNER_FLUSH_FILAMENT','G1 E{length} F{speed}','G1 E15 F{speed}'))
            macro = self.printer.lookup_object('gcode_macro ' + name)
            raw = self.printer.lookup_object('configfile').get_status(self.reactor.monotonic())['config']['gcode_macro ' + name]['gcode']
            if raw.count(old) != 1 or (stage == 'flush' and raw.count('_CLIENT_RETRACT LENGTH={retract_length}') != 1):
                raise ValueError('Review the native re-prime template '+name)
            raw = raw.replace(old,new,1)
            if stage == 'flush':
                raw = raw.replace('_CLIENT_RETRACT LENGTH={retract_length}', '_CLIENT_RETRACT LENGTH=10.0',1)
            original = macro.template
            replacement = copy.copy(original)
            replacement.template = original.template.environment.from_string(raw)
            replacement.name = 'u1x12_reprime:' + name
            return macro, original, replacement
        if not item.get('transition') or stage not in ('extrude', 'flush'):
            return None
        name = 'INNER_MANUAL_FEED_STAGE_EXTRUDE' if stage == 'extrude' else 'INNER_FLUSH_FILAMENT'
        macro = self.printer.lookup_object('gcode_macro ' + name)
        raw = self.printer.lookup_object('configfile').get_status(self.reactor.monotonic())['config']['gcode_macro ' + name]['gcode']
        old, new = ('G1 E70 F{speed}', 'UX_FILAMENT_TRANSITION SPEED={speed}') if stage == 'extrude' else (
            'M109 S{temp}', 'M109 S%.3f' % item['profile']['load_temp'])
        if not isinstance(raw, str) or raw.count(old) != 1:
            raise ValueError('Native transition macro needs review: ' + name)
        if stage == 'flush' and not item.get('transition_done'):
            raise ValueError('The high-to-low clearing/cooling stage did not finish')
        original = macro.template
        replacement = copy.copy(original)
        replacement.template = original.template.environment.from_string(raw.replace(old, new, 1))
        replacement.name = 'u1x12_filament:' + name
        return macro, original, replacement

    def cmd_TRANSITION(self, gcmd):
        item = self.transition_scope
        if item is None or self.job.get('action') != 'load' or self.job['phase'] not in ACTIVE:
            raise gcmd.error('Transition purge is available only inside its active native load stage')
        speed = gcmd.get_float('SPEED', minval=1., maxval=360.)
        toolhead = self.printer.lookup_object('toolhead')
        heater = self._extruder(item['tool_id']).get_heater()
        def advance(length):
            self._checkpoint(item)
            if self._sensor(item['tool_id']) is not True:
                raise ValueError('Filament left the head sensor during transition purging')
            self.gcode.run_script_from_command('G1 E%.3f F%.3f' % (length, speed))
            toolhead.wait_moves()  # Keep cancellation, readings and the E cap bounded.
        item.update(active_target=item['target'], hot_mm_done=0., cooling_mm_done=0., transition_done=False)
        self.job['stage'] = 'hot_purge'
        while item['hot_mm_done'] < item['clear_mm'] - 0.0001:
            length = min(5., item['clear_mm'] - item['hot_mm_done'])
            advance(length)
            item['hot_mm_done'] += length
        self._checkpoint(item)
        target = float(item['profile']['load_temp'])
        self.gcode.run_script_from_command('M104 S%.3f' % target)
        item['active_target'] = target
        self.job['stage'] = 'cooling_purge'
        deadline = self.reactor.monotonic() + self.cooling_timeout
        while True:
            self._checkpoint(item)
            temperature = heater.get_status(self.reactor.monotonic()).get('temperature')
            if not number(temperature):
                raise ValueError('Nozzle temperature unavailable during cooling purge')
            if temperature <= target + 3.:
                break
            if self.reactor.monotonic() >= deadline or item['cooling_mm_done'] >= self.cooling_max_mm - 0.0001:
                raise ValueError('Nozzle did not cool within the transition purge limit')
            length = min(5., self.cooling_max_mm - item['cooling_mm_done'])
            advance(length)
            item['cooling_mm_done'] += length
        item['transition_done'] = True

    def _native(self, item, stage):
        tool = item['tool_id']
        feed, channel = self.feeds[tool]
        before_temp, before_soft = feed._get_filament_temp, feed._get_filament_soft
        substitution = self._transition_template(item, stage)
        previous_scope = self.transition_scope
        # Native routines, retry fix and PC02 handling wrappers remain in charge.
        # Only this synchronous native invocation gets the frozen queue profile.
        feed._get_filament_temp = lambda ch: item['target'] if ch == channel else before_temp(ch)
        feed._get_filament_soft = lambda ch: item['soft'] if ch == channel else before_soft(ch)
        try:
            if substitution is not None:
                macro, original, replacement = substitution
                macro.template = replacement
            if item.get('transition') and stage == 'extrude':
                self.transition_scope = item
            module = feed.module_name
            if not re.fullmatch(r'[A-Za-z0-9_]+', module):
                raise ValueError('Unexpected native feeder name')
            if stage == 'unload':
                command = 'FEED_AUTO MODULE=%s CHANNEL=%d UNLOAD=1' % (module, channel)
            else:
                command = 'FEED_MANUAL MODULE=%s CHANNEL=%d STAGE=%s' % (module, channel, stage)
            self.job['stage'] = stage
            self.gcode.run_script_from_command(command)
            expected = {'prepare':'manual_sta_prepare_finish', 'extrude':'manual_sta_extrude_finish',
                        'flush':'manual_sta_flush_finish', 'finish':'load_finish', 'unload':'unload_finish'}.get(stage)
            if expected and feed.channel_state[channel] != expected:
                raise ValueError('Native %s did not complete for T%d' % (stage, tool + 1))
        finally:
            self.transition_scope = previous_scope
            if substitution is not None:
                macro.template = original
            feed._get_filament_temp, feed._get_filament_soft = before_temp, before_soft

    def _cleanup(self, item, cancel=False):
        feed, channel = self.feeds[item['tool_id']]
        try:
            if cancel and self.job['action'] in ('load','reprime') and item.get('prepared') and feed.manual_feeding[channel]:
                self._native(item, 'cancel')
        except Exception:
            logging.exception('Native manual-filament cleanup failed')
        finally:
            self._extruder(item['tool_id']).get_heater().set_temp(0.)

    def _run_reprime(self, item):
        tool = item['tool_id']
        fresh = self._plan(tool,'reprime')
        if fresh['identity'] != item['identity'] or fresh['profile'] != item['profile']:
            raise ValueError('Stock head or filament assignment changed')
        if abs(self.printer.lookup_object('gcode_move').extrude_factor-1.) > .00001:
            raise ValueError('Set extrusion multiplier to 100% before re-priming')
        for stage in ('extrude','flush'):
            self._transition_template(item,stage)
        ledger = self.reprime_ledger
        ledger.short_begin(tool+1)
        try:
            self._mark_uncertain(item)
            item.update(active_target=item['target'], transition_done=False)
            for stage in ('prepare','extrude','flush','finish'):
                self._checkpoint(item)
                if self._sensor(tool) is not True:
                    raise ValueError('Filament left the head sensor')
                self._native(item,stage)
                if stage == 'prepare':
                    item['prepared'] = True
            self.printer.lookup_object('toolhead').wait_moves()
            self._checkpoint(item)
            if self._sensor(tool) is not True:
                raise ValueError('No filament detected after re-prime')
            ledger.short_end(tool+1,True)
            self._commit(item,'load')
        except BaseException:
            ledger.short_end(tool+1,False)
            raise

    def _run(self):
        self.job.update(phase='running', error=None)
        try:
            while self.job['index'] < len(self.job['items']):
                item = self.job['items'][self.job['index']]
                self._checkpoint(item)
                self._idle()
                if self._sensor(item['tool_id']) is not True:
                    raise ValueError('The selected head no longer senses filament')
                item.update(state='running', error=None)
                if item.get('reprime'):
                    self._run_reprime(item)
                    self.job['index'] += 1
                    continue
                self._mark_uncertain(item)
                if self.job['action'] == 'load':
                    item.update(active_target=item['target'], transition_done=False)
                    for stage in ('prepare', 'extrude', 'flush', 'finish'):
                        self._checkpoint(item)
                        if stage != 'finish' and self._sensor(item['tool_id']) is not True:
                            raise ValueError('Filament left the head sensor during loading')
                        self._native(item, stage)
                        if stage == 'prepare':
                            item['prepared'] = True
                    if self._sensor(item['tool_id']) is not True:
                        raise ValueError('Load routine ended without filament at the head sensor')
                else:
                    # Native completion, not sensor clearance, ends unloading.
                    self._native(item, 'unload')
                self._checkpoint(item)
                self._commit(item)
                self.job['index'] += 1
            self.job.update(phase='complete', stage='complete', error=None)
        except Cancelled:
            if self.job['index'] < len(self.job['items']):
                self._cleanup(self.job['items'][self.job['index']], cancel=True)
            self.job.update(phase='cancelled', stage='cancelled', error=None)
        except Exception as exc:
            item = self.job['items'][self.job['index']]
            try:
                self._cleanup(item, cancel=True)
            except Exception:
                logging.exception('Unable to turn off filament-operation heater')
            if self.cancel_requested:
                # Native handlers may translate a cancellation inside an E
                # chunk into their own G-code error before returning here.
                self.job.update(phase='cancelled', stage='cancelled', error=None)
                return
            item.update(state='failed', error=str(exc)[:1000])
            self.job.update(phase='failed', error=str(exc)[:1000])
            logging.exception('U1-X12 manual filament queue stopped')

    def cmd_QUEUE(self, gcmd):
        request_id = gcmd.get('REQUEST', '')
        action = gcmd.get('ACTION', '').lower()
        raw = gcmd.get('TOOLS', '')
        if not TOKEN.fullmatch(request_id) or action not in ('load', 'unload', 'reprime') or not re.fullmatch(r'[0-9]+(?:,[0-9]+){0,11}', raw):
            raise gcmd.error('Expected LOAD/UNLOAD, physical tool IDs and a request token')
        if self.job['id'] == request_id:
            return  # Lost acknowledgements must never duplicate an operation.
        if self.job['phase'] in ACTIVE + ('failed',):
            raise gcmd.error('Finish or cancel the existing filament queue first')
        tools = [int(n) for n in raw.split(',')]
        if len(set(tools)) != len(tools) or tools != sorted(tools):
            raise gcmd.error('Expected unique physical tool IDs in slot order')
        try:
            self._idle()
            items = [self._plan(tool, action) for tool in tools]
        except Exception as exc:
            raise gcmd.error(str(exc))
        self.cancel_requested = False
        self.control_requests.clear()
        self.job = dict(id=request_id, phase='running', stage='prepare', action=action,
                        error=None, items=items, index=0)
        self._run()

    def cmd_CONTROL(self, gcmd):
        job_id, request_id = gcmd.get('JOB', ''), gcmd.get('REQUEST', '')
        action = gcmd.get('ACTION', '').lower()
        if not TOKEN.fullmatch(request_id) or job_id != self.job['id'] or action not in ('retry', 'skip'):
            raise gcmd.error('Expected the current filament job, RETRY/SKIP and a request token')
        if request_id in self.control_requests:
            return
        if self.job['phase'] != 'failed':
            raise gcmd.error('Retry/skip is available only for the stopped head')
        try:
            self._idle()
        except Exception as exc:
            raise gcmd.error(str(exc))
        self.control_requests.add(request_id)
        if action == 'retry' and self.job.get('action') == 'reprime':
            raise gcmd.error('Cancel this queue and inspect the stopped head before recovery.')
        if action == 'skip':
            self.job['items'][self.job['index']]['state'] = 'skipped'
            self.job['index'] += 1
        self.cancel_requested = False
        self._run()

    def web_cancel(self, web_request):
        job_id = web_request.get_str('job_id')
        if job_id != self.job['id'] or self.job['phase'] not in ACTIVE + ('failed', 'cancelled'):
            raise web_request.error('No matching active filament queue')
        self.cancel_requested = True
        if self.job['phase'] == 'failed':
            self.job.update(phase='cancelled', stage='cancelled', error=None)
        web_request.send({'accepted': True, 'id': job_id, 'stopping_after_current_stage': True})

    def get_status(self, eventtime):
        tools = []
        active = self.job['phase'] in ACTIVE
        try:
            self._idle()
            common_error = self.history_error
        except Exception as exc:
            common_error = str(exc)
        for tool in range(12):
            allowed, reasons, reason, planned = {}, {}, common_error, {}
            try: load_state = self._load_state(tool)
            except Exception: load_state = 'unknown'
            for action in ('reprime', 'load', 'unload'):
                try:
                    if tool >= 4:
                        raise ValueError('AUX pickup and head filament sensors are not qualified')
                    if common_error:
                        raise ValueError(common_error)
                    if active or self.job['phase'] == 'failed':
                        raise ValueError('Finish or cancel the current filament queue')
                    planned = self._plan(tool, action)
                    allowed[action] = True
                    reasons[action] = 'Start manual ' + action
                except Exception as exc:
                    allowed[action], reason = False, str(exc)
                    reasons[action] = reason
            tools.append(dict(tool_id=tool, load_allowed=allowed['load'], unload_allowed=allowed['unload'],
                reprime_allowed=allowed['reprime'], reprime_reason=reasons['reprime'],
                load_state=load_state, load_reason=reasons['load'], unload_reason=reasons['unload'],
                reason=reason or 'Manual load/unload', filament_detected=self._sensor(tool) if tool < 4 else None,
                material=planned.get('profile', {}).get('material'),
                loaded_material=(planned.get('loaded') or {}).get('material')))
        job = copy.deepcopy(self.job)
        if job['index'] < len(job['items']):
            current = job['items'][job['index']]
            tool = current['tool_id']
            state = self._extruder(tool).get_heater().get_status(eventtime)
            job.update(current_tool=tool, temperature=state.get('temperature'), target=current.get('active_target', current['target']))
            feed, channel = self.feeds[tool]
            job['native_stage'] = feed.channel_state[channel]
        return dict(version=VERSION, reprime_version='0.1.0', reprime_connected=self.reprime_ledger is not None, schema=1, live=True, busy=active, ready=bool(self.ready and not self.history_error),
                    history_error=self.history_error,
                    cancel_requested=self.cancel_requested, tools=tools, job=job)


def load_config(config):
    return U1X12Filament(config)
