"""Reproduce the single reviewed Prime10 demo. Never upload or start a print."""
from pathlib import Path
import hashlib, re, sys
import check_export as chk
import shorten_departure as dep
import schedule_attended_preheat as heat
import convert_attended_reslice as conv

def prepare(raw):
    if not __debug__:
        raise RuntimeError('Run without -O to enforce all checks')
    if hashlib.sha256(raw).hexdigest() != 'a8375377f0895a43aa9d09a2a5876a8aa9756921ee39f0348db2253ee7b07ed4':
        raise ValueError('Only the original 36m12s demo export is supported')
    sha=lambda b:hashlib.sha256(b).hexdigest()
    src=raw.decode()
    assert not chk.audit(src)
    assert src.count('===== BEGIN ')==76 and src.count('===== END ')==76
    src=re.sub(r'===== (?:BEGIN|END) (?:Machine start|Change filament|Machine end) G-code =====(?:\\n|\n)?','',src)
    assert '===== BEGIN' not in src and '===== END' not in src
    assert src.count('G1 E10 F1800\nM104 S220 T4 ; preheat T4 time: 47s\nG1 X110 E15 F360')==1
    src=src.replace('G1 E10 F1800\nM104 S220 T4 ; preheat T4 time: 47s\nG1 X110 E15 F360','M104 S220 T4 ; preheat T4 time: 47s\nG1 E10 F1800\nG1 X110 E15 F360')
    src=src.replace('\nBED_MESH_CALIBRATE ADAPTIVE=1 ADAPTIVE_MARGIN=5\n','\nBED_MESH_CALIBRATE ADAPTIVE=0\n')
    assert src.count('\nBED_MESH_CALIBRATE ADAPTIVE=0\n')==1
    first=conv.render(src.encode())
    second,planned=heat.render(first.encode())
    print(heat.verify(first,second))
    final,saved=dep.shorten(second.encode())
    dep.verify(second,final)
    print('Direct',len(saved))
    assert not chk.audit(final),chk.audit(final)
    def moves(s):
     return [line.split(';')[0].strip() for line in s.splitlines() if re.match(r'^G[0123] .*?\bE[+0-9.-]',line)]
    assert moves(raw.decode())==moves(final)
    print(len(moves(final)))
    cmds=[dep.command(l) for l in final.splitlines() if dep.command(l)]
    assert cmds[0].endswith('PRIME10=1') and cmds[0].startswith('UX_DEMO_BEGIN ')
    assert cmds[cmds.index('UX_DEMO_READY')+1:][:3]==['UX_DEMO_HEAT TOOL=5 TEMP=220 WAIT=0','G1 E10 F1800','G1 X110 E15 F360']
    assert cmds[cmds.index('UX_DEMO_FINISH')+1]=='PRINT_END X12_PRIME10=1 X12_RETRACTED=1.5'
    assert not any(re.match('^(M10[49] |T[0-9]|SM_PRINT|=)',c) for c in cmds[cmds.index('UX_DEMO_READY'):])
    assert not any('SM_PRINT_PREEXTRUDE' in c or c.startswith('=') for c in cmds)
    assert sum(c.endswith('WAIT=1') for c in cmds)==71
    assert sum(c=='G1 E10 F1800' for c in cmds)==71
    assert sum(c=='G1 E-10 F1800' for c in cmds)==70
    print('checks passed',sha(final.encode()))
    if sha(final.encode()) != 'c5e1b36b1a258dc0ec551d2adac8b96cf7461c85786f393a1e45358ee0e0973e':
        raise ValueError('Unexpected output, refusing to write')
    return final.encode()

if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit('Usage: python3 prepare_demo.py ORIGINAL.gcode NEW.gcode')
    result = prepare(Path(sys.argv[1]).read_bytes())
    with Path(sys.argv[2]).open('xb') as output:
        output.write(result)
