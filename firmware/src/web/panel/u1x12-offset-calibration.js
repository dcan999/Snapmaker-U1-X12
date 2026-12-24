(() => {
  'use strict';
  const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    value => value.toString(16).padStart(2, '0')).join('');
  const key = 'u1x12-offset-client';
  const client = sessionStorage.getItem(key) || newId();
  sessionStorage.setItem(key, client);
  const endpoint = '/api/u1x12/dock2-swap';
  const dialog = document.createElement('dialog');
  dialog.id = 'u1x12-xyz-calibration';
  dialog.className = 'u1x12-service-dialog';
  dialog.setAttribute('aria-labelledby', 'u1x12-xyz-title');
  dialog.innerHTML = `
    <header class="xyz-header">
      <h2 id="u1x12-xyz-title">XYZ Offset Calibration</h2>
      <button type="button" data-key="close">Close</button>
    </header>
    <div class="xyz-body">
      <div data-key="settings" class="xyz-settings">
        <p data-key="date"></p>
        <div class="xyz-options">
          <label>AUX clean temperature
            <select data-key="temperature" aria-label="AUX clean temperature">
              <option value="180">180 °C</option><option value="190">190 °C</option>
              <option value="200" selected>200 °C</option><option value="210">210 °C</option>
              <option value="220">220 °C</option><option value="230">230 °C</option>
              <option value="240">240 °C</option>
            </select>
          </label>
          <button data-key="view" type="button">View Offsets</button>
        </div>
      </div>
      <p class="xyz-stage" data-key="stage" role="status" aria-live="polite"></p>
      <p class="xyz-readback" data-key="heat" hidden></p>
      <p class="xyz-error" data-key="error" role="alert" hidden></p>
    </div>
    <footer class="xyz-footer">
      <button type="button" data-key="pilot" class="xyz-primary">Start pilot</button>
      <button type="button" data-key="all">Calibrate all 12</button>
      <button type="button" data-key="confirm" class="xyz-primary" hidden></button>
      <button type="button" data-key="stop" class="xyz-stop" hidden>Stop</button>
      <button type="button" data-key="release" class="xyz-primary" hidden>Release interlock</button>
    </footer>
  `;
  document.body.append(dialog);
  const style = document.createElement('style');
  style.textContent = `
    .u1x12-service-dialog {
      color-scheme: dark;
      color: #e4ebfa; background: #0a101c; border: 1px solid #344868;
      border-radius: 12px; width: min(452px, calc(100vw - 24px)); max-width: none;
      height: min(292px, calc(100vh - 20px)); max-height: none;
      box-sizing: border-box; padding: 0; font: 14px/1.35 Inter, sans-serif;
    }
    .u1x12-service-dialog[open] { display: flex; flex-direction: column; }
    .u1x12-service-dialog::backdrop { background: rgb(3 5 10 / .72); }
    .u1x12-service-dialog [hidden] { display: none !important; }
    .u1x12-service-dialog :is(.xyz-header, .xyz-footer) {
      display: flex; align-items: center; justify-content: space-between;
      gap: 8px; padding: 8px 12px; min-height: 54px; flex: 0 0 auto;
      background: #14223a;
    }
    .xyz-header { border-bottom: 1px solid #344868; }
    .xyz-header h2 { margin: 0; font-size: 19px; font-weight: 700; }
    .xyz-body { flex: 1; min-height: 0; padding: 8px 14px; overflow: auto; }
    .xyz-settings p, .xyz-stage, .xyz-readback, .xyz-error { margin: 6px 0; }
    .xyz-stage { font-size: 17px; font-weight: 650; overflow-wrap: anywhere; }
    .xyz-readback { color: #aebdd6; font-variant-numeric: tabular-nums; }
    .xyz-error { color: #ffd3dc; overflow-wrap: anywhere; }
    .xyz-options { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    .xyz-options label { display: grid; gap: 2px; }
    .u1x12-service-dialog .xyz-footer { border-top: 1px solid #344868; justify-content: flex-end; }
    .u1x12-service-dialog :is(button, select), .u1x12-xyz-launch {
      box-sizing: border-box; min-height: 38px; padding: 6px 11px; border-radius: 7px;
      border: 1px solid #3b5177; background: #151f33; color: #e4ebfa;
      font: 600 14px/1.15 Inter, sans-serif; touch-action: manipulation;
    }
    .u1x12-service-dialog option { background: #151f33; color: #e4ebfa; }
    .u1x12-service-dialog .xyz-primary { background: #163866; color: #fff; border-color: #6394ed; }
    .u1x12-service-dialog .xyz-stop { background: #481d2c; color: #ffd3dc; border-color: #b95170; }
    .u1x12-service-dialog :focus-visible, .u1x12-xyz-launch:focus-visible { outline: 2px solid #6394ed; }
    .u1x12-service-dialog button:disabled { opacity: .48; }
    .can-dock-header .u1x12-xyz-launch { margin-left: auto; }
  `;
  document.head.append(style);

  const el = name => dialog.querySelector(`[data-key="${name}"]`);
  const labels = {
    start: 'Plate installed · Start',
    latch: 'Tool is latched',
    clean: 'Nozzle clean · Hands clear',
    plate: 'Plate removed · Hands clear',
    calibration_wipe: 'Run wipe',
    lift_resume: 'Acknowledge & Continue',
  };
  let opened = false;
  let pending = false;
  let online = false;
  let state = null;
  let job = null;
  let handle = null;
  let generation = 0;
  let fault = '';
  let acknowledged = null;
  let releaseArmed = false;

  async function request(value, limit = 850) {
    const abort = new AbortController();
    const deadline = setTimeout(() => abort.abort(), limit);
    try {
      const headers = { 'X-U1X8-Client': client, 'X-U1X8-Action': 'dock2-swap' };
      const options = { headers, cache: 'no-store', signal: abort.signal };
      if (value) {
        headers['Content-Type'] = 'application/json';
        options.method = 'POST';
        options.body = JSON.stringify(value);
      }
      const response = await fetch(endpoint, options);
      const reply = await response.json();
      if (!response.ok) throw new Error(reply.error || 'The calibration service did not accept the action.');
      return reply;
    } finally {
      clearTimeout(deadline);
    }
  }

  function render() {
    const running = job?.phase === 'running';
    const recovery = job?.phase === 'failed' && job.needs_release;
    const showSetup = !running && !recovery;
    el('settings').hidden = !showSetup;
    const record=lastRecord;
    el('date').textContent=record?.date?'Last calibrated · '+new Date(record.date).toLocaleString()+(record.match?' · 12/12 saved':' · Geometry changed'):'No full calibration record';
    el('view').disabled=!record?.date || Object.keys(record.tools||{}).length!==12 || !online || pending;
    el('pilot').textContent='Verify T1, T5 & T9';
    el('pilot').hidden = !showSetup || (!advanced && !!state?.offset_pilot_passed); el('all').hidden = !showSetup || advanced;
    el('pilot').disabled = !online || pending || state?.busy || !state?.available;
    el('all').disabled = el('pilot').disabled || !state?.offset_pilot_passed;
    el('close').disabled = running || pending;
    el('stop').hidden = !running;
    el('stop').disabled = pending;
    const confirm = job?.confirmation;
    el('confirm').hidden = !running || !confirm;
    el('confirm').disabled = !online || pending || confirm === acknowledged;
    el('confirm').textContent = labels[job?.confirmation_kind] || 'Confirm';
    el('release').hidden = !recovery;
    el('release').disabled = !online || pending || state?.busy;
    el('release').textContent = releaseArmed ? 'Clear · Release' : 'Release interlock';
    el('stage').textContent = releaseArmed
      ? 'Verify the stopped carriage, attached nozzle, bed and racks are clear before releasing.'
      : job?.stage || (state?.offset_pilot_passed && record?.match && !advanced ? 'All 12 offsets saved' : state?.offset_pilot_passed ? 'Verification passed · T1, T5, T9'
                                                 : 'Verify T1, T5 and T9 before full calibration.');
    const heat = job?.heating;
    el('heat').hidden = !heat?.heater;
    el('heat').textContent = heat?.heater
      ? `${heat.heater === 'heater_bed' ? 'Bed' : 'Nozzle'} ${heat.temperature_c} / ${heat.target_c} °C` : '';
    el('error').hidden = !fault;
    el('error').textContent = fault;
  }

  async function poll(epoch) {
    if (!opened || epoch !== generation) return;
    try {
      const data = await request();
      if (!opened || epoch !== generation) return;
      if(data.job?.offset_calibration==='all' && data.job.phase==='complete' && job?.phase==='running'){
        window.panel28.info().then(v=>{lastRecord=v.xyz;render()}).catch(()=>{})
      }
      state = data;
      job = data.job?.offset_calibration ? data.job : null;
      online = data.offset_calibration === '0.1.1';
      if (fault === 'Connection interrupted. The printer will stop if the calibration heartbeat expires.') fault = '';
      if (!online) fault = 'Open the managed React display with the hot calibration installer active.';
    } catch {
      if (!opened || epoch !== generation) return;
      online = false;
      fault = 'Connection interrupted. The printer will stop if the calibration heartbeat expires.';
    }
    render();
    if (opened && epoch === generation) handle = setTimeout(() => poll(epoch), 230);
  }

  async function submit(value) {
    if (pending) return;
    pending = true;
    fault = '';
    render();
    try {
      await request(value, 3000);
      if (value.action === 'calibration_start') {
        job = { phase: 'running', stage: 'Checking the printer and both AUX racks.' };
      }
    } catch (error) {
      if (value.action === 'confirm') acknowledged = null;
      fault = error.message;
    } finally {
      pending = false;
      render();
    }
  }

  function start(mode) {
    const temp = Number(el('temperature').value);
    const lift_speed = 800;
    releaseArmed = false;
    void submit({ action: 'calibration_start', mode, id: newId(), clear: true, temp,
      lift_speed, lift_accel: 3200 });
  }
  function close() {
    if (job?.phase === 'running' || pending) return;
    opened = false;
    ++generation;
    clearTimeout(handle);
    dialog.close();
  }
  function open() {
    if (opened) return;
    opened = true;
    releaseArmed = false;
    fault = '';
    lastRecord=null;window.panel28.info().then(v=>{lastRecord=v.xyz;render()}).catch(()=>{});
    dialog.showModal();
    render();
    void poll(++generation);
  }
  el('pilot').addEventListener('click', () => start('pilot'));
  el('all').addEventListener('click', () => start('all'));
  el('close').addEventListener('click', close);
  el('stop').addEventListener('click', () => void submit({ action: 'stop' }));
  el('confirm').addEventListener('click', () => {
    const confirmation = job?.confirmation;
    if (!confirmation || acknowledged === confirmation) return;
    acknowledged = confirmation;
    void submit({ action: 'confirm', confirmation });
  });
  el('release').addEventListener('click', () => {
    if (releaseArmed) {
      releaseArmed = false;
      void submit({ action: 'release', clear: true });
    } else {
      releaseArmed = true;
      render();
    }
  });
  dialog.addEventListener('cancel', event => {
    event.preventDefault();
    close();
  });

  let advanced=false,lastRecord=null;
  window.x12Offsets=(pilot=false)=>{if(!opened){advanced=pilot;open()}};
  el('view').onclick=()=>{
    const record=lastRecord;if(!record?.date)return;
    const d=document.createElement('dialog');d.className='ui28 offsets';document.body.append(d);
    d.innerHTML='<header>Saved XYZ offsets · mm<button>Back</button></header><div class="offsetGrid"></div>';
    for(const [name,xyz] of Object.entries(record.tools)){
      const row=document.createElement('div');
      row.textContent=name.padEnd(4)+xyz.map(v=>v.toFixed(3).padStart(7)).join('');
      d.lastChild.append(row)
    }
    d.querySelector('button').onclick=()=>d.close();d.onclose=()=>d.remove();d.showModal()
  };
  // Resume the panel on reload while this browser owns the pending job.
  void request().then(data => {
    if (data.job?.offset_calibration && data.job?.phase === 'running') open();
  }).catch(() => {});
})();
