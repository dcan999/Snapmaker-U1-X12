"""Compose the SD integration in memory without touching installed Klipper."""
def integrate(text):
    for old,new in (
        ('    def open(self):','    def open(self, endpoint=DOCK_SOCKET):'),
        ('connection.connect(DOCK_SOCKET)','connection.connect(endpoint)'),
        ('self.link.open()', 'self.link.open(self.direct.endpoint())'),
        ("        self.native_cancel = self.gcode.register_command('CANCEL_PRINT', None)", """        from .x12_direct.sd_bridge import Direct
        self.direct = Direct(self, apply_offset)
        self.native_cancel = self.gcode.register_command('CANCEL_PRINT', None)""")):
        if text.count(old)!=1:
            raise ValueError('Unexpected X12 source: '+old)
        text=text.replace(old,new)
    compile(text,'u1x12_print_demo.py','exec')
    return text
