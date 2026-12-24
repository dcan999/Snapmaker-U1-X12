"""Prime10 SD adapter. Called by the X12 integration at Klipper ready."""
from pathlib import Path
from .router import plan
from .terminal import finish_aux

SOCKET = '/run/u1x12-direct/job.sock'
MARKER = b'; X12 PRIME10 PREVIEW ONLY'


REQUEST = b';X12:REQUEST=1'


def requested(head):
    # Only standalone comments count. Orca also embeds escaped settings in its footer.
    lines = head.split(b'\n')[:-1]
    markers = [i for i,line in enumerate(lines)
               if line.strip().startswith((b';X12:REQUEST', b'; X12 PRIME10'))]
    if not markers:
        return False
    if len(markers)!=1 or lines[markers[0]].strip() not in (REQUEST, MARKER):
        raise ValueError('Invalid or ambiguous X12 request')
    if any(line.partition(b';')[0].strip().split()[:1] == [b'PRINT_START']
           for line in lines[:markers[0]]):
        raise ValueError('X12 marker must precede PRINT_START')
    return True


class Direct:
    def __init__(self,demo,apply_offset):
        self.demo = demo
        self.apply_offset = apply_offset
        self.sd = demo.printer.lookup_object('virtual_sdcard')
        self.reader = None
        self.changes = None
        self.final = False
        self.failed = False
        self.original = self.sd.process_gcode_line
        self.sd.process_gcode_line = self.process
        demo.gcode.register_command('UX_DIRECT_END',self.end)
        demo.gcode.register_command('UX_DIRECT_STATUS',self.status)
        demo.gcode.register_command('UX_DIRECT_RC3',self.status)

    def status(self,gcmd):
        gcmd.respond_info('X12 direct rc3 | listener socket=%s | phase=%s' %
                          (Path(SOCKET).is_socket(),self.demo.phase))

    def process(self,line):
        sd,d = self.sd,self.demo
        raw = self.original(line)
        try:
            if sd.current_file is not self.reader:
                self.changes = None
                self.reader = sd.current_file
                self.failed = False
                self.final = False
                self.lines = None
                direct_name = Path(self.reader.name).name.upper().startswith('X12_DIRECT_')
                with Path(self.reader.name).open('rb') as f:
                    head = f.read(65536)
                    if head.startswith(b'UX_DEMO_BEGIN ') and not direct_name:
                        return raw
                    if not requested(head):
                        if direct_name:
                            raise ValueError('Missing X12 Prime10 profile')
                        return raw
                    if sd.file_position or sd.file_size > 1048576:
                        raise ValueError('X12 cannot resume or use unreviewed file')
                    data = head + f.read(1048577)
                if len(data)!=sd.file_size or not data.endswith(b'\n'):
                    raise ValueError('X12 file length changed')
                text = data.decode('utf-8')
                self.route,self.changes = plan(text)
                self.lines = iter(enumerate(text.split('\n')[:-1],1))
                self.offset = 0
                self.final = False
                cfg=d.printer.lookup_object('print_task_config').get_status()
                if (any(cfg['end_unload_filament']) or cfg['flow_calibrate']
                        or cfg['extruder_map_table'][:4] != [0,1,2,3]):
                    raise ValueError('Unexpected X12 job settings')
                if not Path(SOCKET).is_socket():
                    raise ValueError('X12 service unavailable')
            if self.failed:
                raise ValueError('Rejected X12 session. Reload file')
            if self.changes is None:
                if line.strip().startswith((';X12:REQUEST','; X12 PRIME10')):
                    raise ValueError('X12 header outside preflight window')
                return raw
            i,expected = next(self.lines)
            if self.offset!=sd.file_position or line!=expected or raw!=line:
                raise ValueError('X12 file contents or SD position changed')
            self.offset+=len(line.encode())+1
            cmd = self.changes.get(i,raw)
            self.final=cmd=='UX_DIRECT_END'
            return cmd
        except Exception as exc:
            self.failed=True
            if d.phase in ('setup','printing','exchange'):
                d.fault_stop(exc)
            raise d.gcode.error('Direct X12: '+str(exc),action='cancel') from None

    def endpoint(self):
        if self.reader is self.sd.current_file and self.changes is not None:
            return SOCKET
        return '/run/u1x12-print/docks.sock'

    def end(self,gcmd):
        d=self.demo
        if self.endpoint()!=SOCKET or not self.final or d.active!=self.route[-1] or self.failed:
            raise gcmd.error('Unexpected direct end',action='cancel')
        self.final=False
        finish_aux(d,gcmd,self.apply_offset)
        # All heads have been parked. Do not run stock retract or unload.
        commands=['INNER_PRINT_END','TURN_OFF_HEATERS','M107','M107 P2 S0',
                  'SET_PURIFIER_MODE MODE=0','SET_PAUSE_NEXT_LAYER ENABLE=0',
                  'SET_PAUSE_AT_LAYER ENABLE=0 LAYER=0',
                  'SET_GCODE_VARIABLE MACRO=AUTO_FEEDING_BATCH VARIABLE=doing VALUE=False',
                  'SET_GCODE_VARIABLE MACRO=INNER_RESUME VARIABLE=is_pause_on_err VALUE=False',
                  'SET_GCODE_VARIABLE MACRO=INNER_RESUME VARIABLE=pos_e_compensation VALUE=False',
                  'M220 S100','M400','M84']
        d.gcode.run_script_from_command('\n'.join(commands))
