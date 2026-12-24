#!/usr/bin/env python3
"""Compile Cage 0.1.4 + Debian wlroots-0.15 patch with XWayland disabled.

Uses the extracted Debian bookworm cross tools/headers and the existing private
U1X8 runtime libraries. No target software is installed by this build script.
"""
from pathlib import Path
import argparse,os,subprocess,json

root=Path(__file__).resolve().parent
tool=root/'toolchain';src=root/'source/cage-0.1.4';out=root/'out';out.mkdir(exist_ok=True)
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--runtime',default=str(root/'runtime/u1x8-kiosk-v0.1.0'))
args=parser.parse_args()
runtime=Path(args.runtime).resolve()/'lib'
if not (runtime/'libwlroots.so.10').is_file():raise SystemExit('Pass --runtime pointing to an extracted U1X8 native kit')
env=os.environ.copy();env['LD_LIBRARY_PATH']=str(tool/'usr/lib/x86_64-linux-gnu')+':'+str(tool/'lib/x86_64-linux-gnu')
(out/'config.h').write_text('#ifndef CG_CONFIG_H\n#define CG_CONFIG_H\n#define CAGE_HAS_XWAYLAND 0\n#define CAGE_VERSION "0.1.4-u1x8-wayland-only.1"\n#endif\n')
subprocess.run([str(tool/'usr/bin/wayland-scanner'),'server-header',str(root/'sysroot/usr/share/wayland-protocols/stable/xdg-shell/xdg-shell.xml'),str(out/'xdg-shell-protocol.h')],env=env,check=True)
cc=tool/'usr/bin/aarch64-linux-gnu-gcc-12'
flags=['--sysroot='+str(tool),'-B'+str(tool/'usr/lib/gcc-cross/aarch64-linux-gnu/12')+'/',
 '-B'+str(tool/'usr/aarch64-linux-gnu/bin')+'/', '-B'+str(tool/'usr/aarch64-linux-gnu/lib')+'/',
 '-std=c11','-O2','-g','-fstack-protector-strong','-D_FORTIFY_SOURCE=2','-fPIE','-DWLR_USE_UNSTABLE',
 '-I'+str(out),'-I'+str(src),'-I'+str(root/'sysroot/usr/include'),'-I'+str(root/'sysroot/usr/include/pixman-1'),
 '-I'+str(root/'sysroot/usr/include/libdrm')]
commands=[];objects=[]
for name in ('cage','idle_inhibit_v1','output','render','seat','util','view','xdg_shell'):
 obj=out/(name+'.o');cmd=[str(cc)]+flags+['-c',str(src/(name+'.c')),'-o',str(obj)]
 subprocess.run(cmd,env=env,check=True);commands.append(cmd);objects.append(str(obj));print('Compiled',name,flush=True)
cmd=[str(cc)]+flags+objects+['-o',str(out/'cage'),'-pie','-Wl,-z,relro,-z,now','-Wl,-rpath-link,'+str(runtime),
 str(runtime/'libwayland-server.so.0'),str(runtime/'libwlroots.so.10'),str(runtime/'libxkbcommon.so.0'),str(runtime/'libpixman-1.so.0'),'-lm']
subprocess.run(cmd,env=env,check=True);commands.append(cmd)
(root/'compile-commands.json').write_text(json.dumps(commands,indent=2)+'\n')
print('Linked',out/'cage',flush=True)
