(() => {
  'use strict';
  const id = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    value => value.toString(16).padStart(2, '0')).join('');
  const clientKey = 'u1x12-aux-filament-client';
  const client = sessionStorage.getItem(clientKey) || id();
  sessionStorage.setItem(clientKey, client);
  const endpoint = '/api/u1x12/dock2-swap';
  const materials = ['PLA', 'PLA-CF', 'PLA-WOOD', 'PETG', 'PETG-CF', 'PETG-GF', 'ABS', 'ABS-GF',
    'ASA', 'ASA-CF', 'TPU', 'PVA', 'PC', 'PC-CF', 'PC-GF', 'PA', 'PA-CF', 'PA-GF',
    'PA6', 'PA6-CF', 'PA6-GF', 'PAHT-CF', 'OTHER'];
  const labels = {
    filament_start: 'Tool parked · Plate on · Start',
    filament_insert: 'Filament inserted · Hands clear',
    filament_latch: 'Tool latched · Hands clear',
    filament_remove: 'Filament removed · Hands clear',
  };
  const dialog = document.createElement('dialog');
  dialog.id = 'u1x12-aux-filament';
  dialog.className = 'u1x12-service-dialog';
  dialog.setAttribute('aria-labelledby', 'u1x12-aux-filament-title');
  dialog.innerHTML = `
    <header class="xyz-header">
      <h2 id="u1x12-aux-filament-title"></h2>
      <button type="button" data-key="close">Close</button>
    </header>
    <div class="xyz-body">
      <div data-key="settings" class="xyz-settings">
        <div class="xyz-options">
          <label>Filament <select data-key="material" aria-label="Filament material"></select></label>
          <label>Nozzle temperature <select data-key="temp" aria-label="Nozzle temperature"></select></label>
        </div>
        <p>Purge position X135/Y5 · Both racks UP · Z20 clearance</p>
      </div>
      <p class="xyz-stage" data-key="stage" role="status" aria-live="polite"></p>
      <p class="xyz-readback" data-key="heat" hidden></p>
      <p class="xyz-error" data-key="error" role="alert" hidden></p>
    </div>
    <footer class="xyz-footer">
      <button type="button" data-key="start" class="xyz-primary">Start</button>
      <button type="button" data-key="confirm" class="xyz-primary" hidden></button>
      <button type="button" data-key="retry" hidden>Retry feed</button>
      <button type="button" data-key="extruded" class="xyz-primary" hidden>Extruded</button>
      <button type="button" data-key="stop" class="xyz-stop" hidden>Stop</button>
      <button type="button" data-key="release" class="xyz-primary" hidden>Release interlock</button>
    </footer>
  `;
  document.body.append(dialog);
  const el = key => dialog.querySelector(`[data-key="${key}"]`);
  const option = (element, value, label) => {
    const choice = document.createElement('option');
    choice.value = value;
    choice.textContent = label;
    element.append(choice);
  };
  option(el('material'), '', 'Choose material');
  materials.forEach(material => option(el('material'), material,
    material === 'OTHER' ? 'Other rigid' : material === 'PLA-WOOD' ? 'Wood PLA' : material));
  option(el('temp'), '', 'Factory profile');
  for (let temp = 170; temp <= 300; temp += 5) option(el('temp'), String(temp), `${temp} °C`);

  let selection = null;
  let job = null;
  let state = null;
  let launched = null;
  let open = false;
  let pending = false;
  let online = false;
  let fault = '';
  let shown = null;
  let releaseArmed = false;
  let timer = null;
  let generation = 0;

  async function request(payload, limit = 850, route=endpoint) {
    const abort = new AbortController();
    const deadline = setTimeout(() => abort.abort(), limit);
    try {
      const headers = { 'X-U1X8-Client': client, 'X-U1X8-Action': 'dock2-swap' };
      const opts = { headers, cache: 'no-store', signal: abort.signal };
      if (payload) {
        headers['Content-Type'] = 'application/json';
        opts.method = 'POST';
        opts.body = JSON.stringify(payload);
      }
      const response = await fetch(route, opts);
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'The AUX filament action was rejected.');
      return result;
    } finally { clearTimeout(deadline); }
  }

  function redraw() {
    const active = job?.phase === 'running';
    const stopped = job?.phase === 'failed' && job.needs_release;
    const setup = !active && !stopped && !pending && !plan?.active && selection?.material==='OTHER' && job?.phase !== 'complete';
    const confirmation = job?.confirmation;
    const flow = active && confirmation && job?.confirmation_kind === 'filament_flow';
    const buttonLocked = !online || pending || shown === confirmation;
    const mode = job?.filament_service || selection?.mode || 'load';
    const tool = job?.tool || selection?.tool;
    el('start').textContent = mode === 'reprime' ? 'Re-prime' : mode === 'load' ? 'Start Load' : 'Start Unload';
    dialog.querySelector('h2').textContent = `T${tool || '—'} ${mode === 'reprime' ? 'Re-prime' : mode === 'load' ? 'Load' : 'Unload'}`;
    if(plan?.active)dialog.querySelector('h2').textContent+=' · '+(plan.i+1)+'/'+plan.items.length;
    el('settings').hidden = el('start').hidden = !setup;
    el('start').disabled = pending || !online || !state?.available || state?.busy
      || !el('material').value || (el('material').value === 'OTHER' && !el('temp').value);
    el('temp').disabled=mode==='reprime';
    if(mode==='reprime'&&['TPU','OTHER'].includes(el('material').value))el('start').disabled=true;
    el('close').disabled = active || pending;
    el('stop').hidden = !active;
    el('stop').disabled = pending;
    el('release').hidden = !stopped;
    el('release').disabled = pending || !online || state?.busy;
    el('release').textContent = releaseArmed ? 'Clear · Release' : 'Release interlock';
    el('confirm').hidden = !active || !confirmation || !!flow;
    el('confirm').disabled = buttonLocked;
    el('confirm').textContent = labels[job?.confirmation_kind] || 'Confirm';
    el('retry').hidden = el('extruded').hidden = !flow;
    el('retry').disabled = el('extruded').disabled = buttonLocked;
    el('stage').textContent = releaseArmed
      ? 'Inspect the stopped carriage, attached nozzle, bed, and racks before release.'
      : job?.stage || 'Plate installed, tubes seated, paths clear. Stay clear until parked.';
    const heat = job?.heating;
    el('heat').hidden = !heat?.target_c;
    el('heat').textContent = heat?.target_c ? `Nozzle ${heat.temperature_c} / ${heat.target_c} °C` : '';
    el('error').hidden = !fault;
    el('error').textContent = fault;
  }

  async function poll(epoch) {
    if (!open || epoch !== generation) return;
    try {
      let oldPending=pending; const beforeId=launched; const snapshot = await request(); oldPending = oldPending || beforeId!==launched;
      if (!open || epoch !== generation) return;
      state = snapshot;
      online = snapshot.filament_service === '0.1.4';
      const candidate = snapshot.job;
      if (!oldPending && !pending && candidate?.filament_service && candidate.id === launched) job = candidate;
      progressQueue(snapshot,oldPending);
      if(epoch!==generation)return;
      if (!online) fault = 'AUX filament service is unavailable.';
      if (online && fault === 'Connection interrupted.') fault = '';
    } catch {
      if (!open || epoch !== generation) return;
      online = false;
      dropPlan();
      fault = 'Connection interrupted.';
    }
    redraw();
    if (open && epoch === generation) timer = setTimeout(() => poll(epoch), 230);
  }


  async function assignments(){
    const r=await fetch('/api/u1x8/filaments',{cache:'no-store',signal:AbortSignal.timeout(3000)});
    if(!r.ok)throw Error('Cannot read materials. Reopen Load.');
    const data=await r.json();
    if(!data.live||data.schema!==1||!Array.isArray(data.tools))throw Error('Check Toolheads materials.');
    return n=>{
      const list=data.tools.filter(t=>t.tool_id===n-1),t=list[0];
      return list.length===1&&t.assigned===true&&materials.includes(t.material)?t.material:''
    };
  }
  async function send(value) {
    if (pending) return;
    pending = true;
    fault = '';
    redraw();
    try {
      if(value.action==='filament_start'){
        if(value.mode==='reprime'){
          const r=await fetch('/api/u1x8/mcus',{cache:'no-store',signal:AbortSignal.timeout(4000)});
          const m=await r.json();
          if(!r.ok||m.live!==true||!m.rows?.some(x=>x.tool_id===value.tool-1&&x.connected===true))throw Error('Verify tool connection.');
        }
        value.service_ui='0211';
        const get=await assignments();
        if(!value.material||get(value.tool)!==value.material||document.hidden||!open)
          throw Error('Check T'+value.tool+' in Toolheads and reopen Load.');
      }
      await request(value, 3000);
      if (value.action === 'filament_start') {
        launched = value.id;
        sessionStorage.setItem('u1x12-aux-filament-job', launched);
        job = { id: launched, phase: 'running', stage: 'Checking the printer and both racks.',
          filament_service: value.mode, tool: value.tool };
      }
    } catch (error) {
      shown = null;
      dropPlan(); fault = error.message;
      if (value.action === 'filament_start') {
        // Reconcile an uncertain acknowledgement against the server's ID.
        launched = value.id;
        sessionStorage.setItem('u1x12-aux-filament-job', launched);
      }
    } finally {
      pending = false;
      redraw();
    }
  }

  function start() {
    if (el('start').disabled || !selection) return;
    releaseArmed = false;
    const value = el('temp').value;
    void send({ action: 'filament_start', tool: selection.tool, mode: selection.mode,
      material: el('material').value, temperature: value === '' ? null : Number(value),
      lift_speed: 400, lift_accel: 1000, id: id() });
  }
  function respond(choice) {
    const confirmation = job?.confirmation;
    if (!confirmation || shown === confirmation) return;
    shown = confirmation;
    void send(choice ? { action: 'filament_choice', confirmation, choice }
                     : { action: 'confirm', confirmation });
  }
  function hide() {
    if (pending || job?.phase === 'running') return;
    if(plan?.active)dropPlan();
    open = false;
    ++generation;
    clearTimeout(timer);
    dialog.close();
  }
  function show(tool, mode, material, resume) {
    if (open) return;
    selection = { tool, mode, material };
    job = resume || null; online=false;
    if (!resume) launched = null;
    el('material').value = materials.includes(material) ? material : '';
    const select=el('material');
    select.style.display=mode==='load'?'none':'';
    select.parentElement.querySelector('strong')?.remove();
    if(mode==='load'){
      const tag=document.createElement('strong');tag.style.cssText='display:block;padding:10px 0;color:#8edaff';
      tag.textContent=select.value||'Set in Toolheads';select.after(tag);
    }
    el('temp').value = '';
    fault = '';
    shown = null;
    releaseArmed = false;
    open = true;
    dialog.showModal();
    redraw();
    void poll(++generation);
  }
  el('start').addEventListener('click', start);
  el('close').addEventListener('click', hide);
  el('stop').addEventListener('click', () => void send({ action: 'stop' }));
  el('retry').addEventListener('click', () => respond('retry'));
  el('extruded').addEventListener('click', () => respond('extruded'));
  el('confirm').addEventListener('click', () => respond(null));
  el('material').addEventListener('change', redraw);
  el('temp').addEventListener('change', redraw);
  el('release').addEventListener('click', () => {
    if (releaseArmed) {
      releaseArmed = false;
      void send({ action:'release', clear: true });
    } else {
      releaseArmed = true;
      redraw();
    }
  });
  dialog.addEventListener('cancel', event => { event.preventDefault(); hide(); });

  // One transient plan. A reload can recover the current service, never its successors.
  let plan=null, picking=false, leaving=false;
  const panel=document.createElement('dialog');
  panel.id='x12q';
  panel.innerHTML=`<style>
  #x12q{box-sizing:border-box;margin:auto;padding:8px 9px;width:470px;max-width:99vw;height:308px;max-height:99vh;background:#101923;color:white;border:1px solid #50667b;border-radius:12px;font:16px sans-serif}
  #x12q::backdrop{background:#02070ce6}
  #x12q [hidden]{display:none!important}
  #x12q section{display:flex;align-items:center;gap:6px;justify-content:space-between}
  #x12q main{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;margin:6px 0}
  #x12q article{display:flex;gap:2px;min-width:0}
  #x12q button,#x12q select{border:1px solid #475c70;background:#233348;color:white;height:42px;font:bold 15px sans-serif;border-radius:7px;padding:0 7px;min-width:0}
  #x12q article button{box-sizing:border-box;display:flex;align-items:center;justify-content:center;flex-direction:column;flex:1;height:46px;gap:2px;padding:0;font:700 16px/18px sans-serif;font-variant-numeric:tabular-nums}
  #x12q article button span{font:600 12px/14px sans-serif;color:#bdd1ea}
  #x12q article button[aria-pressed=true] span{color:#d5fff4}
  #x12q select{width:61px;font:13px sans-serif;padding:0}
  #x12q button[aria-pressed=true],#x12q .go{background:#04665e;border-color:#5bf1cd}
  #x12q .go{margin-left:auto} #x12q button:disabled{opacity:.45}
  #x12q output{display:block;height:43px;overflow:auto;font:15px/20px sans-serif;color:#b9d7ee}
  #x12q aside{height:180px;display:grid;place-content:center;white-space:pre-line;text-align:center;font-size:20px}
  </style><section><strong></strong><button>All eligible</button><button>Clear</button><button>Back</button></section>
  <main></main><aside hidden></aside><output></output><section><button>Stock controls</button><button class="go">Start</button></section>`;
  document.body.append(panel);
  const [all,clear,back,original,go]=panel.querySelectorAll('button');
  const grid=panel.querySelector('main'), note=panel.querySelector('output'), info=panel.querySelector('aside');
  window.x12Prime=()=>{if(!picking&&!open&&!pending&&!panel.open&&!plan)void picker(null,null,true)};
  let origin, modeQ, rows=[], serial=0, currentStock=null;
  async function stock(data){
    const ac=new AbortController(),limit=setTimeout(()=>ac.abort(),data?6500:2800);
    try{
      const opts={signal:ac.signal,cache:'no-store',headers:{'X-U1X8-Action':'manual-filament'}};
      if(data) Object.assign(opts,{method:'POST',body:JSON.stringify(data),headers:{...opts.headers,'Content-Type':'application/json'}});
      const r=await fetch('/api/u1x12/filament-workflow',opts),s=await r.json();
      if(!r.ok || (!data && (!s.live || !s.ready || s.version!=='0.1.2')))throw Error(s.error||'Stock service unavailable');
      return s;
    }finally{clearTimeout(limit)}
  }
  function chosen(){return rows.filter(r=>r.on)}
  function refresh(){
    const list=chosen(), multi=list.length>1, aux=list.filter(r=>r.n>4);
    rows.forEach(r=>r.b.setAttribute('aria-pressed',String(r.on)));
    const bad=modeQ==='load'?aux.find(r=>!r.m.value||(multi&&r.m.value==='OTHER')):modeQ==='reprime'?aux.find(r=>!r.m.value||['TPU','OTHER'].includes(r.m.value)):multi&&aux.find(r=>!r.m.value||r.m.value==='OTHER');
    go.disabled=!list.length||!!bad;
    go.textContent=(modeQ==='reprime'?'Re-prime':modeQ==='load'?'Load':'Unload')+' ('+list.length+')';
    if(aux.length&&!bad){
      note.textContent=modeQ==='load'?'Plate on. Feed to gears. Seat tubes. Stay clear through parking. Watch purge.':
      modeQ==='unload'?'Plate on. Keep paths clear. Remove filament only after all tools park.':'Plate on. Tubes seated. Keep clear and watch purge.';
      return;
    }
    if(modeQ==='reprime'){
      note.textContent=bad?'T'+bad.n+' needs a rigid factory material.':'Already loaded · rigid 0.4 mm only. Check AUX materials. Watch for flow. +25 mm / −10 mm.';
      return;
    }
    if(modeQ==='load'){
      note.textContent=bad?(bad.m.value?'Load Other one tool at a time.':'Set T'+bad.n+' material in Toolheads, then reopen Load.'):multi&&aux.length?'Uses Toolheads materials. Feed goes straight to flush. Watch each nozzle for flow.':'Change materials in Toolheads.';
      return;
    }
    note.textContent=bad?'Set T'+bad.n+' material in Toolheads or unload it separately.':'Check materials before unloading. Tools run in number order.';
  }
  function exitQ(){if(!picking)return; ++serial;picking=false;panel.close()}
  back.onclick=exitQ;
  original.onclick=()=>{if(!origin)return;exitQ(); leaving=true;try{origin.click()}finally{leaving=false}};
  panel.oncancel=e=>{e.preventDefault();exitQ()};
  all.onclick=()=>{rows.forEach(r=>r.on=r.ok);refresh()};
  clear.onclick=()=>{rows.forEach(r=>r.on=false);refresh()};
  async function picker(page,button,prime=false){
    const k=++serial;origin=button; picking=true;rows=[];grid.replaceChildren();
    modeQ=prime?'reprime':button.classList.contains('load-button')?'load':'unload';
    panel.querySelector('strong').textContent=prime?'Re-prime':'X12 · '+modeQ.toUpperCase();
    all.hidden=clear.hidden=back.hidden=grid.hidden=false;original.hidden=true;
    info.hidden=true;go.disabled=all.disabled=clear.disabled=true;go.textContent='Start';
    note.textContent='Checking printer…';if(!panel.open)panel.showModal();
    try{
      const [s,a,assigned,sensors]=await Promise.all([stock(),request(null,2500),assignments(),
       request(null,3000,'/api/u1x12/pa1').catch(e=>({error:e.message}))]);
      if(k!==serial)return;
      if(s.busy||s.job.phase==='failed'||a.busy||a.job?.needs_release)throw Error('Finish or recover the previous operation in Stock controls.');
      if(prime&&(s.reprime_version!=='0.1.0'||s.reprime_connected!==true))throw Error('Re-prime helper missing. Restart Klipper.');
      const tiles=page?Array.from(page.querySelectorAll('.manager-tool')):[];
      const online=new Set();
      if(prime){
        const r=await fetch('/api/u1x8/mcus',{cache:'no-store',signal:AbortSignal.timeout(4000)});
        const m=await r.json();if(k!==serial)return;
        if(!r.ok||m.live!==true||!Array.isArray(m.rows))throw Error('Check Hardware Diagnostics.');
        for(const device of m.rows)if(device.connected===true&&Number.isInteger(device.tool_id))online.add(device.tool_id+1)
      }
      for(let n=1;n<=12;n++){
        const tile=tiles.find(t=>t.querySelector('.manager-id')?.textContent.trim()==='T'+n);
        const details=s.tools[n-1], aux=n>4;
        let sensor=sensors[n];
        let ok=aux?!!(sensor?.[modeQ]===true&&sensor.material===assigned(n)&&a.available&&a.filament_service==='0.1.4'&&(prime?online.has(n):tile&&!tile.classList.contains('offline'))):details?.[modeQ+'_allowed']===true;
        const box=document.createElement('article'),b=document.createElement('button'),m=document.createElement('select');
        const row={n,b,m,ok,on:!prime&&ok&&!!tile?.classList.contains('selected')};
        b.textContent='T'+n+(ok?'':' ×');b.style.opacity=ok?'1':'.5';
        b.onclick=()=>{if(!ok){note.textContent=aux?(sensors.error||sensor?.reason||(sensor?.state==='loaded'&&modeQ==='load'?'Already loaded':sensor?.state==='unloaded'&&modeQ!=='load'?'Already unloaded':'Check AUX service and material.')):details?.[modeQ+'_reason']||'Unavailable';return}
          row.on=!row.on;refresh()};
        rows.push(row);grid.append(box);box.append(b);
        const type=assigned(n);
        if(type)option(m,type,type);
        const tag=document.createElement('span');
        if(aux)row.update=next=>{
          const prev=ok,old=sensor;
          sensor=next[n];sensors.error=next.error;
          ok=row.ok=!!(sensor?.[modeQ]===true&&sensor.material===type&&a.available&&a.filament_service==='0.1.4'&&(prime?online.has(n):tile&&!tile.classList.contains('offline')));
          if(!ok)row.on=false;
          if(prev===ok&&old?.sense===sensor?.sense&&old?.reason===sensor?.reason)return false;
          b.firstChild.nodeValue='T'+n+(ok?'':' ×');b.style.opacity=ok?'1':'.5';
          tag.textContent=(type||'Unassigned')+(sensor?(sensor.sense===null?' · ?':sensor.sense?' · IN':' · OUT'):'');
          return true;
        };
        tag.textContent=(type||'Unassigned')+(aux&&sensor?(sensor.sense===null?' · ?':sensor.sense?' · IN':' · OUT'):'');b.append(tag);
      }
      async function follow(){
        if(!picking||serial!==k||!panel.open)return;
        if(!document.hidden){
          const next=await request(null,2000,'/api/u1x12/pa1').catch(e=>({error:e.message}));
          if(!picking||serial!==k||!panel.open)return;
          let changed=false;
          for(const row of rows)if(row.update?.(next))changed=true;
          if(changed)refresh();
          if(next.error)note.textContent='AUX unavailable · '+next.error;
        }
        setTimeout(follow,1250);
      }
      setTimeout(follow,1250);
      clear.disabled=all.disabled=false;refresh();if(sensors.error)note.textContent='AUX unavailable · '+sensors.error;
    }catch(e){if(k===serial)note.textContent=e.message}
  }
  function finishQ(msg){
    plan=null;currentStock=null; picking=true; ++serial;
    grid.hidden=all.hidden=clear.hidden=go.disabled=true;
    back.hidden=info.hidden=false;original.hidden=!origin;info.textContent=msg;
    note.textContent='Check printer status before starting another queue.';
    if(!panel.open)panel.showModal();
  }
  function nextAux(p){
    if(plan!==p)return;
    if(document.hidden||open||pending){finishQ('Queue interrupted');return}
    const r=p.items[p.i];
    panel.close();
    show(r.n,p.mode,r.material);
    if(p.items.length===1&&r.material==='OTHER'){plan=null;redraw();return}
    const v={action:'filament_start',tool:r.n,mode:p.mode,material:r.material,temperature:null,lift_speed:400,lift_accel:1000,id:id()};
    if(p.mode==='load'&&p.items.length>1)v.batch_tools=p.items.map(x=>x.n);
    p.active=v.id;
    void send(v);
  }
  async function runQueue(){
    if(!picking||go.disabled||plan)return;
    picking=false;
    if(document.hidden||!panel.open)return;
    const p=plan={items:chosen().map(r=>({n:r.n,material:r.m.value})),mode:modeQ,i:0};
    const ids=p.items.filter(r=>r.n<=4).map(r=>r.n-1);
    if(!ids.length){nextAux(p);return}
    grid.hidden=all.hidden=clear.hidden=back.hidden=original.hidden=true;
    info.hidden=false;info.textContent=p.mode==='reprime'?'Re-priming stock tools…':'Starting stock queue…';note.textContent='AUX starts after stock tools finish.';
    go.textContent='Stop queue';go.disabled=true;
    const token=id();
    try{
      const ack=await stock({action:p.mode,tool_ids:ids,request_id:token});
      if(!ack.accepted||ack.id!==token)throw Error('Stock request unverified');
      currentStock=token;go.disabled=false;
      while(plan===p){
        await new Promise(r=>setTimeout(r,400));
        if(plan!==p)return;
        const s=await stock(),j=s.job;
        if(plan!==p)return;
        if(j.id!==token||s.error||j.error||s.cancel_requested||!['starting','running','complete'].includes(j.phase))
          throw Error(j.error||s.error||'Stock queue stopped');
        info.textContent=(j.current_tool!=null?'T'+(j.current_tool+1):'Stock')+' · '+(j.stage||j.phase)+'\n'+(j.index||0)+' / '+p.items.length+' finished';
        if(j.phase!=='complete'||s.busy)continue;
        if(j.action!==p.mode||j.items.length!==ids.length||!j.items.every((x,i)=>x.tool_id===ids[i]&&x.state==='complete'))throw Error('Stock result mismatch');
        currentStock=null;p.i=ids.length;
        if(p.i===p.items.length){finishQ('Stock queue complete');return}
        nextAux(p);return;
      }
    }catch(e){if(plan===p)finishQ('No further AUX starts.\n'+e.message.slice(0,95))}
  }
  go.onclick=async()=>{
    if(!currentStock){void runQueue();return}
    const token=currentStock;plan=null;go.disabled=true;
    try{await stock({action:'cancel',job_id:token});finishQ('Stop requested')}
    catch(e){finishQ('Stop unverified. Check stock queue.')}
  };
  function dropPlan(){if(plan){plan=null;fault='Remaining queue cleared. Check current tool.'}}
  el('stop').addEventListener('click',dropPlan,true);
  document.addEventListener('visibilitychange',()=>{if(document.hidden&&open)dropPlan()});
  function progressQueue(snapshot,oldPending){
    const p=plan;if(!p||!p.active||oldPending||pending)return;
    const j=snapshot.job;
    if(!online||!snapshot.available||j?.id!==p.active||j.tool!==p.items[p.i].n||j.filament_service!==p.mode||
       j.needs_release||!['running','complete'].includes(j.phase)){dropPlan();return}
    if(j.phase!=='complete'||snapshot.busy!==false)return;
    p.active=null;
    if(++p.i===p.items.length){plan=null;return}
    hide();nextAux(p);
  }
  document.addEventListener('click',event=>{
    if(leaving||open||panel.open||!(event.target instanceof Element))return;
    const button=event.target.closest('button.load-button:not(.filament-start),button.unload-button:not(.filament-start)');
    const page=button?.closest('.toolheads-page:not(.fixed-dock-test)');
    if(!page||button.disabled)return;
    event.preventDefault();event.stopImmediatePropagation();void picker(page,button);
  },true);
  function capture(event) {
    if (!(event.target instanceof Element) || open) return;
    const page = event.target.closest('.toolheads-page:not(.fixed-dock-test)');
    if (!page) return;
    const button = event.target.closest('button.load-button:not(.filament-start), button.unload-button:not(.filament-start)');
    const queued = page.querySelector('button.filament-start');
    const tile = button ? page.querySelector('.manager-tool.selected') : queued && event.target.closest('.manager-tool');
    if (!tile || (button && button.disabled) || tile.classList.contains('offline')) return;
    if (!button && !queued) return;
    const tool = Number(tile.querySelector('.manager-id')?.textContent?.trim().replace(/^T/, ''));
    if (!Number.isInteger(tool) || tool < 5 || tool > 12) return;
    const mode = (button || queued).classList.contains('unload-button') ? 'unload' : 'load';
    const assigned = tile.querySelector('.manager-material')?.getAttribute('aria-label') || '';
    event.preventDefault();
    event.stopImmediatePropagation();
    show(tool, mode, assigned);
  }
  document.addEventListener('click', capture, true);

  void request().then(snapshot => {
    state = snapshot;
    if (snapshot.filament_service !== '0.1.4') return;
    launched = sessionStorage.getItem('u1x12-aux-filament-job');
    const existing = snapshot.job;
    if (existing?.id === launched && existing?.filament_service
        && (existing.phase === 'running' || existing.needs_release)) {
      show(existing.tool, existing.filament_service, existing.material, existing);
    }
  }).catch(() => {});

})();
