"""Read-only ADC observations of the stock U1 latch inputs on the AUX heads."""

import math

VERSION = '0.1.1'
REPORT_INTERVAL = .100
MAX_AGE = .75
# Both inputs were near the top of their ADC range in the released capture.
# Values between the stock asserted band and this open band are ambiguous.
OPEN_MIN = .95
# Same resistance bounds and pull-up as the stock park detector.
# These bands are for comparing observations, not for granting motion.
INPUTS = {
    'active': ('PB1', 47000. / (4700. + 47000.)),
    'grab_valid': ('PA3', 390. / (4700. + 390.)),
}


class AuxLatch:
    def __init__(self, config):
        self.printer = config.get_printer()
        pins = self.printer.lookup_object('pins')
        optional = self.printer.lookup_object('u1dd_optional')
        self.channels = {}
        self.history = {}
        tools = optional.get_status(self.printer.get_reactor().monotonic())['present_tools']
        for index in tools:
            tool = {}
            for signal, (pin, limit) in INPUTS.items():
                name = f'aux{index - 4}:{pin}'
                adc = pins.setup_pin('adc', name)
                adc.setup_adc_sample(.001, 6, minval=0., maxval=1., range_check_count=0)
                adc.setup_adc_callback(REPORT_INTERVAL, self.tracker(name, limit))
                tool[signal] = adc, name, limit
            self.channels[f'T{index + 1}'] = tool

    def tracker(self, name, limit):
        def seen(stamp, value):
            state = (carriage_input(value, limit) if 0. <= value <= 1.
                     and math.isfinite(stamp) else 'unknown')
            old = self.history.get(name)
            stable = bool(old and old[0] == state and .025 <= stamp-old[1] <= .16)
            self.history[name] = (state, stamp, stable)
        return seen

    def stable_now(self, expected, now):
        # Prechecks only. A state transition still needs two new reports.
        if set(self.channels) != {'T%d' % n for n in range(5,13)}:
            return False
        for label, channels in self.channels.items():
            wanted = 'asserted' if label == 'T%d' % (expected or 0) else 'open'
            if set(channels) != set(INPUTS):
                return False
            for adc, name, limit in channels.values():
                reading = self._reading(adc, now)
                if reading is None or reading[2] > .15 or carriage_input(reading[0],limit) != wanted:
                    return False
                if self.history.get(name) != (wanted,reading[1],True):
                    return False
        return True

    def _reading(self, adc, eventtime, after=None):
        value, acquired = adc.get_last_value()
        mcu = adc.get_mcu()
        age = mcu.estimated_print_time(eventtime) - acquired
        if (self.printer.get_state_message()[1] != 'ready' or mcu.is_shutdown()
                or not math.isfinite(acquired) or acquired <= 0. or not math.isfinite(value) or not 0. <= value <= 1.
                or not math.isfinite(age) or not -REPORT_INTERVAL <= age < MAX_AGE
                or (after is not None and acquired <= mcu.estimated_print_time(after))):
            return None
        return value, acquired, max(0., age)

    def carriage_snapshot(self, eventtime, after=None):
        """Read all AUX heads using only the two carriage signals."""
        result = {}
        for label, channels in self.channels.items():
            observations = [
                (self._reading(adc, eventtime, after), limit) for adc, _pin, limit in channels.values()
            ]
            tool = int(label[1:])
            if any(reading is None for reading, _ in observations):
                result[tool] = 'unavailable', ()
                continue
            states = [carriage_input(reading[0], limit) for reading, limit in observations]
            state = ('mounted' if all(value == 'asserted' for value in states)
                     else 'released' if all(value == 'open' for value in states) else 'unknown')
            result[tool] = state, tuple(reading[1] for reading, _limit in observations)
        return result

    def wait_carriage(self, expected, changed_after, check):
        """Require two fresh sample pairs on each head and one expected mount."""
        reactor = self.printer.get_reactor()
        deadline = reactor.monotonic() + 2.
        previous = None
        while True:
            check()
            now = reactor.monotonic()
            snapshot = self.carriage_snapshot(now, changed_after)
            state = {tool: pair[0] for tool, pair in snapshot.items()}
            expected_state = {tool: 'mounted' if tool == expected else 'released' for tool in range(5, 13)}
            if state == expected_state:
                times = {tool: pair[1] for tool, pair in snapshot.items()}
                if previous is not None and all(all(a > b for a, b in zip(times[tool], previous[tool]))
                                                for tool in times):
                    return
                if previous is None:
                    previous = times
            else:
                previous = None
            if now >= deadline:
                waiting = ', '.join(f'T{tool} {state.get(tool, "unavailable")}'
                                    for tool in expected_state if state.get(tool) != expected_state[tool])
                requested = f'T{expected} mounted' if expected is not None else 'all AUX heads released'
                raise self.printer.command_error(
                    f'Could not verify {requested} from fresh carriage feedback. '
                    f'{waiting or "The readings did not repeat."}')
            reactor.pause(min(deadline, now + .01))

    def get_status(self, eventtime):
        result = {}
        for tool, channels in self.channels.items():
            observations = {}
            for signal, (adc, pin, limit) in channels.items():
                reading = self._reading(adc, eventtime)
                observations[signal] = {'pin': pin, 'adc': None, 'age_s': None, 'within_stock_band': None}
                if reading is not None:
                    value, _acquired, age = reading
                    observations[signal].update(adc=round(value, 6), age_s=round(age, 3),
                                                within_stock_band=value < limit)
            result[tool] = observations
        return {'version': VERSION, 'tools': result, 'qualified': False}


def carriage_input(value, active_limit):
    if value < active_limit:
        return 'asserted'
    if value >= OPEN_MIN:
        return 'open'
    return 'unknown'


def load_config(config):
    return AuxLatch(config)
