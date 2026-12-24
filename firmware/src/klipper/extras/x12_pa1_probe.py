# X12 PA1 v0.1.0 diagnostic only
class Probe:
    def __init__(self, config):
        p = config.get_printer()
        self.clock = p.get_reactor().monotonic
        self.rows = {}
        pins = p.lookup_object("pins")
        for i in range(8):
            name = "aux%d" % i
            if p.lookup_object("mcu " + name, None) is None:
                continue
            adc = pins.setup_pin("adc", name + ":PA1")
            adc.setup_adc_sample(.001, 6)
            adc.setup_adc_callback(.100, self.callback(name))
    def callback(self, name):
        def sample(read_time, value):
            old = self.rows.get(name)
            active = value < 1504.0 / (4700 + 1504)
            count = old[2]+1 if old and old[1]==active else 1
            self.rows[name] = (value, active, count, self.clock())
        return sample
    def get_status(self, eventtime):
        now = self.clock()
        return {name:dict(adc=value, age_ms=int(1000*(now-stamp)),
                          in_range=active if count>=2 and now-stamp<.5 else None)
                for name,(value,active,count,stamp) in self.rows.items()}

def load_config(config):
    return Probe(config)
