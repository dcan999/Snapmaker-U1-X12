"""Read-only accounting for the 6-layer interleaved X12 demo, relative E only."""
import re,sys
from pathlib import Path
def audit(data):
    issues=[]
    s=data.split('; EXECUTABLE_BLOCK_END')[0]
    if re.search(r'(?m)^M82\b|^G1[01](?: |$)|^M221\b',s) or not re.search(r'(?m)^M83\b',s):
        raise ValueError('Unsupported extrusion mode or override')
    if 'SM_PRINT_PREEXTRUDE_FILAMENT ' in s: issues.append('Stock pre-extrusion still present')
    if s.count('G1 X110 E15 F360')!=1: raise ValueError('Expected one T1 front line')
    def moves(block):
        for raw in block.splitlines():
            cmd=raw.partition(';')[0].strip()
            if re.match(r'^G[0123] ',cmd):
                m=re.search(r'\bE([-+\d.]+)',cmd)
                if m: yield (float(m[1]),bool(re.search(r'\b[XY]',cmd)))
    before,after=s.split('G1 X110 E15 F360')
    if list(moves(before))!=[(10,False)]: issues.append('T1 missing or unexpected front recovery')
    active=1
    debt=0.
    picks=0
    seen={1}
    first=[1]
    for line in after.splitlines():
        cmd=line.split(';')[0].strip()
        m=re.fullmatch(r'T(\d+)|UX_DEMO_TOOL TOOL=(\d+)',cmd)
        if m:
            t=int(m[1])+1 if m[1] is not None else int(m[2])
            if active==t: continue
            if abs(debt-10)>.001: issues.append(f'T{active} park {debt:.4f}')
            picks+=1
            if t not in seen: first.append(t)
            seen.add(t)
            active=t
            debt=10.
            pending=True
        for e,xy in moves(line):
            if picks and pending:
                if xy or abs(e-10)>.001: issues.append(f'Pickup {picks} T{active} first E {e:g} XY={xy}')
                pending=False
            if e>0 and xy and debt>.001:
                issues.append(f'T{active} still retracted {debt:.4f} before deposition')
                debt=0.
            if e>0 and not xy and e>debt+.001: issues.append(f'T{active} extra feed {e-debt:.4f}')
            debt=max(0.,debt-e)
    if picks!=70 or first!=[1,5,9,2,6,10,3,7,11,4,8,12] or active!=1 or pending:
        raise ValueError('Unexpected demo sequence')
    end=re.findall(r'(?m)^PRINT_END X12_PRIME10=1 X12_RETRACTED=([.\d]+)\s*$',s)
    if len(end)!=1 or abs(float(end[0])-debt)>.001 or debt>10: issues.append(f'Check PRINT_END, prior debt {debt:g}')
    return issues
if __name__=='__main__':
    errors=audit(Path(sys.argv[1]).read_text(encoding='utf-8-sig'))
    print(*errors,sep='\n')
    print('Review required' if errors else 'PASS T1 front + 70 transitions + end parameter. E accounting only. No print authorization.')
    sys.exit(bool(errors))
