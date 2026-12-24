"""Optional, read-only electrical telemetry from the AHUB INA238 pair."""
# SPDX-License-Identifier: GPL-3.0-or-later

from collections import deque
from itertools import islice
import logging
import secrets
import struct
import threading

VERSION = 1
FRAME = struct.Struct('<IHBhHhHH')
CONFIG_COMMAND = 'config_u1x12_dpm oid=%c addr1=%c addr2=%c'
RATE_COMMAND = 'query_u1x12_dpm oid=%c hz=%c epoch=%c'
POLL_INTERVAL = .04
STALE_AFTER = .35
NORMAL_HZ = 50
BENCH_HZ = 200
BENCH_SECONDS = 120.
RING_FRAMES = 2048
DOCKS = ('dock2', 'dock3', 'combined')


def signed_energy(p0, p1, seconds):
    """Return the positive and returned watt-hours of a linear interval."""
    if p0 * p1 < 0:
        fraction = abs(p0) / (abs(p0) + abs(p1))
        first = p0 * fraction * seconds / 7200.
        second = p1 * (1. - fraction) * seconds / 7200.
        return max(first, second), -min(first, second)
    area = (p0 + p1) * seconds / 7200.
    return max(area, 0.), max(-area, 0.)


class PowerStats:
    def __init__(self):
        self.peak_a = self.min_a = self.min_v = self.max_v = None
        self.consumed_wh = self.returned_wh = 0.
        self.latest = None

    def observe(self, timestamp, value, adjacent):
        if value is None:
            self.latest = None
            return
        amps, volts, watts = value
        if adjacent and self.latest is not None:
            previous, prior = self.latest
            consumed, returned = signed_energy(prior[2], watts, timestamp - previous)
            self.consumed_wh += consumed
            self.returned_wh += returned
        self.latest = timestamp, value
        self.peak_a = amps if self.peak_a is None else max(self.peak_a, amps)
        self.min_a = amps if self.min_a is None else min(self.min_a, amps)
        if volts is not None:
            self.min_v = volts if self.min_v is None else min(self.min_v, volts)
            self.max_v = volts if self.max_v is None else max(self.max_v, volts)

    def reset_peaks(self):
        self.peak_a = self.min_a = self.min_v = self.max_v = None

    def snapshot(self, now):
        live = self.latest is not None and -.05 <= now - self.latest[0] <= STALE_AFTER
        amps, volts, watts = self.latest[1] if live else (None, None, None)
        return {'live': live, 'current_a': amps, 'voltage_v': volts,
                'power_w': watts, 'peak_a': self.peak_a, 'min_a': self.min_a,
                'min_v': self.min_v, 'max_v': self.max_v,
                'consumed_wh': self.consumed_wh, 'returned_wh': self.returned_wh,
                'net_wh': self.consumed_wh - self.returned_wh}


class PowerMeasurements:
    def __init__(self, shunts):
        # Raw signed VSHUNT at ADCRANGE=1 is 1.25 microvolts per count.
        self.amps_per_count = tuple(1.25 / value for value in shunts)
        self.stats = {name: PowerStats() for name in DOCKS}
        self.frames = deque(maxlen=RING_FRAMES)
        self.session = secrets.token_hex(8)
        self.cursor = self.lost_frames = self.peak_reset_count = 0
        self.sequence = self.timestamp = None

    def new_stream(self):
        self.sequence = self.timestamp = None
        for stats in self.stats.values():
            stats.latest = None

    def observe(self, timestamp, frame, hz):
        _, sequence, flags, shunt1, bus1, shunt2, bus2, pair_us = frame
        adjacent = False
        if self.sequence is not None:
            distance = (sequence - self.sequence) & 0xffff
            if distance == 0 or distance > 0x8000 or timestamp <= self.timestamp:
                return
            elapsed = timestamp - self.timestamp
            adjacent = distance == 1 and elapsed <= 1.6 / hz
            self.lost_frames += distance - 1
        self.sequence, self.timestamp = sequence, timestamp

        values = []
        for index, (shunt, bus) in enumerate(((shunt1, bus1), (shunt2, bus2))):
            if flags & (1 << index) and bus <= 0x7fff:
                amps, volts = shunt * self.amps_per_count[index], bus * .003125
                values.append((amps, volts, amps * volts))
            else:
                values.append(None)
        first, second = values
        total = None if first is None or second is None else (
            first[0] + second[0], None, first[2] + second[2])
        for name, value in zip(DOCKS, (first, second, total)):
            self.stats[name].observe(timestamp, value, adjacent)

        self.cursor += 1
        self.frames.append((self.cursor, timestamp, sequence, hz, pair_us,
                            shunt1 if first else None, bus1 if first else None,
                            shunt2 if second else None, bus2 if second else None,
                            first, second, total))

    def reset_peaks(self):
        for stats in self.stats.values():
            stats.reset_peaks()
        self.peak_reset_count += 1

    def read_frames(self, cursor, limit):
        oldest = self.cursor - len(self.frames) + 1
        if cursor is None:
            cursor = self.cursor
        if cursor > self.cursor or cursor < 0:
            raise ValueError('Invalid DPM sample cursor')
        skipped = max(0, oldest - 1 - cursor)
        first = max(0, cursor + 1 - oldest)
        frames = list(islice(self.frames, first, first + limit))
        return {'session': self.session, 'cursor': frames[-1][0] if frames else cursor,
                'skipped': skipped, 'frames': frames, 'lost_frames': self.lost_frames}


class DockPowerMonitor:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.enabled = config.getboolean('enabled', False)
        self.mcu_name = config.get('mcu', 'ahub').strip()
        self.addresses = tuple(config.getint('address%d' % index, default,
                                             minval=0x40, maxval=0x4f)
                               for index, default in ((1, 0x4d), (2, 0x47)))
        if self.enabled and self.addresses[0] == self.addresses[1]:
            raise config.error('DPM INA238 addresses must be distinct')
        self.measurements = PowerMeasurements(tuple(
            config.getint('shunt%d_microohms' % index, 500, minval=1, maxval=10000)
            for index in (1, 2)))
        self.mcu = None
        self.oid = self.rate_command = None
        self.hz = self.epoch = 0
        self.bench_deadline = 0.
        self.queue = deque(maxlen=16)
        self.lock = threading.Lock()
        self.packets_dropped = 0
        self.reason = 'waiting for AHUB' if self.enabled else 'disabled'
        self.timer = self.reactor.register_timer(self._poll)
        self.printer.register_event_handler('klippy:ready', self._ready)
        self.printer.register_event_handler('klippy:shutdown', self._offline)
        self.printer.register_event_handler('klippy:disconnect', self._offline)
        self.printer.lookup_object('webhooks').register_endpoint(
            'u1x12_dpm/samples', self._web_samples)
        gcode = self.printer.lookup_object('gcode')
        gcode.register_command('DPM_RESET_PEAKS', self.cmd_reset_peaks,
                               desc='Clear DPM current and voltage extrema')
        gcode.register_command('DPM_RATE', self.cmd_rate,
                               desc='Set DPM sampling to 50 Hz or idle-only 200 Hz')
        if self.enabled:
            self.mcu = self.printer.lookup_object('mcu ' + self.mcu_name, None)
            if self.mcu is not None:
                self.mcu.register_config_callback(self._build_config)
            else:
                self.reason = 'AHUB unavailable'

    def _build_config(self):
        if self.mcu.get_constants().get('U1X12_DPM_REV') not in (1, '1'):
            self.reason = 'AHUB firmware has no DPM support'
            return
        config_command = self.mcu.try_lookup_command(CONFIG_COMMAND)
        if config_command is None or self.mcu.try_lookup_command(RATE_COMMAND) is None:
            self.reason = 'AHUB DPM command dictionary mismatch'
            return
        pins = self.printer.lookup_object('pins')
        if any('%s:gpio%d' % (self.mcu_name, pin) in pins.active_pins
               for pin in (3, 4)):
            self.reason = 'AHUB GPIO3 or GPIO4 already assigned'
            return
        for pin in (3, 4):
            pins.lookup_pin('%s:gpio%d' % (self.mcu_name, pin))
        self.oid = self.mcu.create_oid()
        self.mcu.add_config_cmd('config_u1x12_dpm oid=%d addr1=%d addr2=%d'
                                % (self.oid, *self.addresses))
        self.rate_command = self.mcu.lookup_command(
            RATE_COMMAND, cq=self.mcu.alloc_command_queue())
        self.mcu.register_response(self._receive, 'sensor_bulk_data', self.oid)

    def _receive(self, params):
        data = bytes(params['data'])
        if not data or len(data) > 51 or len(data) % FRAME.size:
            return
        with self.lock:
            if len(self.queue) == self.queue.maxlen:
                self.packets_dropped += 1
            self.queue.append(data)

    def _set_rate(self, hz):
        old_epoch = self.epoch
        epoch = old_epoch % 31 + 1
        try:
            self.rate_command.send([self.oid, hz, epoch])
        except Exception:
            logging.exception('Unable to start the optional AHUB DPM reader')
            self.reason = 'AHUB DPM transport unavailable'
            return False
        self.epoch = epoch
        self.hz = hz
        self.measurements.new_stream()
        self.reason = 'waiting for INA238 data'
        self.bench_deadline = (self.reactor.monotonic() + BENCH_SECONDS
                               if hz == BENCH_HZ else 0.)
        self.reactor.update_timer(self.timer, self.reactor.NOW)
        return True

    def _ready(self):
        if self.rate_command is not None:
            self._set_rate(NORMAL_HZ)

    def _offline(self, *args):
        self.reactor.update_timer(self.timer, self.reactor.NEVER)
        self.measurements.new_stream()
        if self.enabled:
            self.reason = 'Klipper unavailable'
        self.hz = 0
        with self.lock:
            self.queue.clear()

    def _idle(self, now):
        stats = self.printer.lookup_object('print_stats', None)
        return stats is not None and stats.get_status(now)['state'] in (
            'standby', 'complete', 'cancelled', 'error')

    def _poll(self, eventtime):
        if self.hz == BENCH_HZ and (
                eventtime >= self.bench_deadline or not self._idle(eventtime)):
            if not self._set_rate(NORMAL_HZ):
                self._offline()
                return self.reactor.NEVER
        with self.lock:
            packets = list(self.queue)
            self.queue.clear()
        now = self.mcu.estimated_print_time(eventtime)
        for packet in packets:
            for frame in FRAME.iter_unpack(packet):
                if frame[2] >> 3 != self.epoch:
                    continue
                when = self.mcu.clock_to_print_time(self.mcu.clock32_to_clock64(frame[0]))
                if -.05 <= now - when < 2.:
                    self.measurements.observe(when, frame, BENCH_HZ if frame[2] & 4 else NORMAL_HZ)
        return eventtime + POLL_INTERVAL

    def get_status(self, eventtime):
        now = self.mcu.estimated_print_time(eventtime) if self.hz else -1.
        reading = {name: stats.snapshot(now)
                   for name, stats in self.measurements.stats.items()}
        if reading['combined']['live']:
            state, reason = 'live', None
        elif reading['dock2']['live'] or reading['dock3']['live']:
            state, reason = 'partial', 'One INA238 channel is unavailable'
        else:
            state = 'unavailable' if self.enabled else 'disabled'
            reason = ('No fresh INA238 readings' if self.measurements.timestamp is not None
                      else self.reason)
        return {'revision': VERSION, 'state': state, 'reason': reason,
                'sample_hz': self.hz, 'lost_frames': self.measurements.lost_frames,
                'dropped_packets': self.packets_dropped,
                'peak_reset_count': self.measurements.peak_reset_count, **reading}

    def _web_samples(self, request):
        cursor = request.get_int('cursor', None)
        limit = request.get_int('limit', 160)
        if not 1 <= limit <= 256:
            raise self.printer.command_error(
                'DPM sample limit must be 1–256')
        try:
            request.send(self.measurements.read_frames(cursor, limit))
        except ValueError as exc:
            raise self.printer.command_error(str(exc))

    def cmd_reset_peaks(self, gcmd):
        if not self.hz:
            raise gcmd.error('DPM acquisition is unavailable')
        self.measurements.reset_peaks()
        gcmd.respond_info('DPM current and voltage extrema reset')

    def cmd_rate(self, gcmd):
        hz = gcmd.get_int('HZ')
        if hz not in (NORMAL_HZ, BENCH_HZ):
            raise gcmd.error('DPM supports HZ=50 or HZ=200')
        if self.rate_command is None or not self.hz:
            raise gcmd.error('DPM acquisition is unavailable')
        if hz == BENCH_HZ and not self._idle(self.reactor.monotonic()):
            raise gcmd.error('200 Hz DPM capture requires an idle print job')
        if hz != self.hz and not self._set_rate(hz):
            raise gcmd.error('DPM transport unavailable')
        gcmd.respond_info('DPM sampling at %d Hz' % hz)


def load_config(config):
    return DockPowerMonitor(config)
