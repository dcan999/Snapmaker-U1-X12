"""Offline app selection and display validation for the U1X8 native launcher.

App contracts describe readiness and fonts without changing the supplied UI.
The original offscreen demo remains usable through an explicit --app path.
"""
import json
import os
import time
from pathlib import Path

CURRENT_APP = Path('/userdata/u1x8-apps/current')
LEGACY_APP = Path('/oem/u1x8-offscreen-v0.1.0/app')


def select_app(requested=None):
    path = Path(requested) if requested else (CURRENT_APP if os.path.lexists(CURRENT_APP) else LEGACY_APP)
    path = path.resolve(strict=True)
    if not (path / 'index.html').is_file():
        raise RuntimeError('Offline app index.html was not found: ' + str(path))
    return path


def load_contract(app):
    path = app / 'u1x8-app.json'
    if not path.exists():
        if app == LEGACY_APP.resolve():
            return None
        raise RuntimeError('Offline app needs u1x8-app.json: ' + str(app))
    if path.stat().st_size > 16384:
        raise RuntimeError('Unexpectedly large offline app contract')
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get('schema') != 1 or data.get('mode') != 'demo':
        raise RuntimeError('This launcher requires a schema 1 offline demo app')
    for key in ('id', 'version', 'mount_selector', 'expected_title'):
        if not isinstance(data.get(key), str) or not 1 <= len(data[key]) <= 200:
            raise RuntimeError('Invalid offline app contract field: ' + key)
    texts = data.get('expected_visible_text')
    if not isinstance(texts, list) or not texts or len(texts) > 32 or any(not isinstance(x, str) or not x or len(x) > 200 for x in texts):
        raise RuntimeError('Invalid expected app text')
    fonts = data.get('font_checks')
    if not isinstance(fonts, list) or not fonts or len(fonts) > 32:
        raise RuntimeError('Invalid app font checks')
    for font in fonts:
        if not isinstance(font, dict) or not isinstance(font.get('family'), str) or not 1 <= len(font['family']) <= 100 or font.get('weight') not in range(100, 1000, 100):
            raise RuntimeError('Invalid app font check')
    return data


def validate_page(ws, contract, width=480, height=320):
    selector = contract['mount_selector'] if contract else '.screen[data-demo=true]'
    ready = '(()=>{const e=document.querySelector(' + json.dumps(selector) + ');return document.readyState==="complete"&&!!e&&e.children.length>0})()'
    deadline = time.monotonic() + 10
    while not ws.evaluate(ready):
        if time.monotonic() > deadline:
            raise RuntimeError('Expected React demo did not mount')
        time.sleep(.1)
    ws.evaluate('(async()=>{await document.fonts.ready;return true})()')
    if contract:
        # A nonexistent family can pass FontFaceSet.check through fallback.
        # Require actual loaded FontFace objects for every bundled weight.
        expression = '''(async()=>{
          const config=__CONFIG__;
          const fonts={};
          for(const f of config.font_checks){
            const loaded=await document.fonts.load(f.weight+' 12px '+JSON.stringify(f.family));
            fonts[f.family+' '+f.weight]=loaded.length>0&&loaded.every(x=>x.status==='loaded');
          }
          const e=document.querySelector(config.mount_selector);
          const b=e.getBoundingClientRect();
          return {title:document.title,demo:document.querySelector('meta[name="u1x8-mode"]')?.content,
            viewport:[innerWidth,innerHeight],screen:[screen.width,screen.height],dpr:devicePixelRatio,
            app_rect:[b.x,b.y,b.width,b.height],fonts,
            expected_text:config.expected_visible_text.every(x=>e.innerText.includes(x)),
            bodyOverflow:document.documentElement.scrollWidth>innerWidth||document.documentElement.scrollHeight>innerHeight};
        })()'''.replace('__CONFIG__', json.dumps(contract))
        metrics = ws.evaluate(expression)
        if metrics['title'] != contract['expected_title'] or metrics['demo'] != 'demo' or not metrics['expected_text']:
            raise RuntimeError('Unexpected offline app content: ' + str(metrics))
        if metrics['app_rect'] != [0, 0, width, height] or metrics['bodyOverflow']:
            raise RuntimeError('React screen did not fill the LCD at 1:1 pixels: ' + str(metrics))
    else:
        metrics = ws.evaluate('({title:document.title,demo:document.querySelector(".mode-label").textContent,tools:[...document.querySelectorAll(".tool-name")].map(x=>x.textContent),viewport:[innerWidth,innerHeight],screen:[screen.width,screen.height],dpr:devicePixelRatio,fonts:{inter:document.fonts.check("12px Inter"),mono:document.fonts.check(\'12px "JetBrains Mono"\')}})')
        if metrics['demo'] != 'DEMO MODE' or metrics['tools'] != ['T' + str(i) for i in range(8)]:
            raise RuntimeError('Unexpected original offline mock demo content')
    if metrics['viewport'] != [width, height] or metrics['screen'] != [width, height] or metrics['dpr'] != 1:
        raise RuntimeError('Native browser did not get a real 480x320 display: ' + str(metrics))
    if not all(metrics['fonts'].values()):
        raise RuntimeError('Offline app fonts were not ready: ' + str(metrics['fonts']))
    return metrics
