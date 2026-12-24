"""Preflight the X12 Prime10 PLA dialect. One-based physical tools internally."""
import math
import re

START = 'PRINT_START\nDEFECT_DETECTION_START\nSET_PRINT_STATS_INFO TOTAL_LAYER=*\nSET_PRINT_STATS_INFO CURRENT_LAYER=0\nTIMELAPSE_START\nM140 S55\nM104 T0 S140\nM204 S10000\nG28 X Y\nT0\nG90\nDEFECT_DETECTION_DETECT_BED\nSM_PRINT_CHECK_SWITCH_EXTRUDER\nSM_PRINT_EXTRUDER_PREHEAT EXTRUDER=1 TEMP=140\nSM_PRINT_AUTO_FEED EXTRUDER=0\nSM_PRINT_FLOW_CALIBRATE EXTRUDER=0\nSM_PRINT_EXTRUDER_PREHEAT EXTRUDER=2 TEMP=140\nSM_PRINT_AUTO_FEED EXTRUDER=1\nSM_PRINT_FLOW_CALIBRATE EXTRUDER=1\nSM_PRINT_EXTRUDER_PREHEAT EXTRUDER=3 TEMP=140\nSM_PRINT_AUTO_FEED EXTRUDER=2\nSM_PRINT_FLOW_CALIBRATE EXTRUDER=2\nSM_PRINT_AUTO_FEED EXTRUDER=3\nSM_PRINT_FLOW_CALIBRATE EXTRUDER=3\nM104 S0 T0 A0\nM104 S0 T1 A0\nM104 S0 T2 A0\nM104 S0 T3 A0\nM104 T0 S130\nT0\nM106 S255\nM106 P2 S0\nMOVE_TO_DISCARD_FILAMENT_POSITION\nM109 T0 S130\nROUGHLY_CLEAN_NOZZLE_WITH_DISCARD\nMOVE_TO_XY_IDLE_POSITION_EXTRUDER\nG28 Z I140 J140\nDETECT_BED_PLATE\nG90\nG0 Z5 F10000\nMOVE_TO_DISCARD_FILAMENT_POSITION\nM109 S170\nROUGHLY_CLEAN_NOZZLE\nMOVE_TO_XY_IDLE_POSITION_EXTRUDER\nFINELY_CLEAN_NOZZLE_STAGE_1\nM104 S130\nG0 Z5 F10000\nMOVE_TO_DISCARD_FILAMENT_POSITION\nROUGHLY_CLEAN_NOZZLE\nMOVE_TO_XY_IDLE_POSITION_EXTRUDER\nFINELY_CLEAN_NOZZLE_STAGE_2\nM106 S255\nM109 S130\nM190 S55\nM107 P2\nG90\nG0 Z5 F10000\nG28 Z\nBED_MESH_CALIBRATE ADAPTIVE=1 ADAPTIVE_MARGIN=5\nG90\nG1 Z1.5\nG0 X10 Y3 Z2 F18000\nM109 S220\nG1 Z0.2\nM83\n'.splitlines()
BODY = set('G21 G90 G91 M83 M106 M107 M400 M73 SET_PRESSURE_ADVANCE SET_PRINT_STATS_INFO SET_VELOCITY_LIMIT DEFECT_DETECTION_DETECT EXCLUDE_OBJECT_END EXCLUDE_OBJECT_START TIMELAPSE_TAKE_FRAME'.split())
HEATER = re.compile(r'M10([49]) (?:S(220|70|0) T(\d+)|T(\d+) S(220|70|0))')
MOVE = re.compile(r'[XYZEF][-+]?(?:\d+(?:\.\d*)?|\.\d+)')
HEADING = re.compile('===== (BEGIN|END) (Machine start|Machine end|Change filament) G-code =====')


def plan(text):
    commands, edits = [], {}
    for n,raw in enumerate(text.split('\n'),1):
        c = raw.partition(';')[0].strip()
        if HEADING.fullmatch(c) or raw.strip()==';SIDECAR:REQUEST=1':
            edits[n]='; X12'
        elif c:
            commands.append((n,c))
    def require(ok,reason):
        if not ok:
            raise ValueError('Line %d: %s'%(n,reason))
    upcoming=[int(c[1:])+1 for _,c in commands if re.fullmatch(r'T\d+',c)][2:]
    route=[1]
    debt,first,hot,absolute=10.,True,True,True
    start=None
    ready=False
    setup=[]
    pending=None
    preheat=None
    for j,(n,c) in enumerate(commands):
        op=c.split()[0]
        if start is None:
            if c=='PRINT_START':
                start=n
            else:
                require(op in ('EXCLUDE_OBJECT_DEFINE','M73','M106'),'unsupported header')
                continue
        if not ready:
            if c!='G1 E10 F1800':
                if op!='M73':
                    setup.append('SET_PRINT_STATS_INFO TOTAL_LAYER=*' if re.fullmatch(
                        r'SET_PRINT_STATS_INFO TOTAL_LAYER=[1-9]\d*',c) else c)
                continue
            require(setup==START,'expected Prime10 stock T1 startup at 220/55')
            ready=True
            edits[n]='UX_DEMO_READY\n'+c
        active=route[-1]
        if op=='PRINT_END':
            require(re.fullmatch(r'PRINT_END X12_PRIME10=1 X12_RETRACTED=\d+(?:\.\d+)?',c),'end syntax')
            require(not first and hot and absolute and 0<=debt<=10 and not pending and not preheat,'final state')
            require(active==1 or active>=5,'finish on T1 or an AUX head')
            require(max(route)>=5,'no AUX change')
            trailer=[cmd for _,cmd in commands[j+1:]]
            require(trailer in (['TIMELAPSE_STOP'],['TIMELAPSE_STOP','M73 P100 R0']),'end sequence')
            tools=','.join(map(str,sorted(set(route))))
            edits[start]='UX_DEMO_BEGIN INITIAL_TOOL=1 TOOLS='+tools+' PRIME10=1\nPRINT_START'
            if active==1:
                edits[n]='UX_DEMO_FINISH\nPRINT_END X12_PRIME10=1 X12_RETRACTED=%.6f'%debt
            else:
                edits[n]='UX_DIRECT_END'
            return route,edits
        if re.fullmatch(r'T\d+',c):
            t=int(c[1:])+1
            upcoming.pop(0)
            require(1<=t<=12 and absolute,'selector or XY mode')
            if t!=active:
                require(not first and abs(debt-10.)<=.001 and commands[j-1][1]=='M400','park debt or synchronization')
                require(pending==t and preheat in (None,t),'missing tool wait or preheat mismatch')
                debt,first,hot=10.,True,False
                pending=preheat=None
                route.append(t)
            edits[n]='UX_DEMO_TOOL TOOL=%d'%t
        elif op in ('M104','M109'):
            match=HEATER.fullmatch(c)
            require(match,'heater syntax or unsupported temperature')
            wait=match[1]=='9'
            temp=int(match[2] or match[5])
            t=int(match[3] or match[4])+1
            require(1<=t<=12 and (not wait or temp==220),'heater index or wait')
            if wait and t!=active:
                require([x for _,x in commands[j+1:j+3]]==['M400','T%d'%(t-1)],'unpaired heater wait')
                pending=t
                edits[n]='; X12 wait after pickup'
                continue
            if t==active:
                if temp!=220:
                    require(abs(debt-10.)<=.001,'cooling before retract')
                hot=wait or (hot and temp==220)
            else:
                require(temp==220 and t in upcoming,'unsupported parked heater plan')
                if upcoming[0]!=t:
                    edits[n]='; X12 only preheat the next head'
                    continue
                require(preheat in (None,t),'heater conflict')
                preheat=t
            edits[n]='UX_DEMO_HEAT TOOL=%d TEMP=%d WAIT=%d'%(t,0 if temp==70 else temp,wait)
        elif op in ('G0','G1'):
            fields={}
            for word in c.split()[1:]:
                require(MOVE.fullmatch(word) and word[0] not in fields,'move syntax')
                value=float(word[1:])
                require(math.isfinite(value),'invalid coordinate')
                fields[word[0]]=value
            e=fields.get('E',0.)
            if not e:
                continue
            pure=not set(fields).intersection('XYZ')
            require(hot and absolute,'extrusion before heat wait or in relative XYZ mode')
            require(not first or (pure and abs(e-10.)<=.001),'first recovery')
            require(e<=0 or (e<=debt+.001 if pure else debt<=.001),'recovery mismatch')
            debt,first=max(0.,debt-e),False
            require(debt<=10.001,'excess retract')
        elif op in ('G90','G91'):
            absolute=op=='G90'
        elif op in ('M140','M220','G92'):
            require(c in ('M140 S55','M220 S100','G92 E0'),'unexpected bed, speed or reset')
        else:
            require(op in BODY,'unsupported '+op)
    raise ValueError('Missing print end')
