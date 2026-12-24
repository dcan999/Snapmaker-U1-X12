(() => {
  'use strict';
  const statusUrl = '/api/u1x12/manual-tools';
  const commandUrl = '/api/u1x12/dock2-swap';
  const id = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), b =>
    b.toString(16).padStart(2, '0')).join('');
  const client = sessionStorage.getItem('x12-manual-client') || id();
  sessionStorage.setItem('x12-manual-client', client);
  const headers = {'X-U1X8-Client': client, 'X-U1X8-Action': 'dock2-swap'};
  let status = {}, intent = null, currentId = null, posting = false, error = '';
  let installedGroup, originalGroup, lastPoll = 0, reading = false;

  function button(text, className = '') {
    const control = document.createElement('button');
    control.textContent = text;
    control.className = className;
    return control;
  }

  const style = document.createElement('style');
  style.textContent = `
    .tool-action-group[data-x12-original][hidden] { display: none !important }
    .manager-tool[data-x12-mounted] { outline: 2px solid #38bdf8; outline-offset: -2px }
    #x12-manual-dialog { background: #172033; color: #f8fafc; border: 1px solid #334155;
      border-radius: 10px; width: min(90vw, 410px); padding: 16px; font: 15px/1.35 system-ui }
    #x12-manual-dialog::backdrop { background: #020617d9 }
    #x12-manual-dialog h2 { font-size: 19px; margin: 0 }
    #x12-manual-dialog p { margin: 10px 0 }
    #x12-manual-dialog footer { display: flex; gap: 8px; justify-content: flex-end }
    #x12-manual-dialog button { min-height: 40px; padding: 0 16px; border-radius: 6px;
      border: 1px solid #475569; background: #1e293b; color: inherit }
    #x12-manual-dialog button:disabled { opacity: .45 }
    #x12-manual-dialog .x12-primary { background: #1d4ed8 }
    #x12-manual-dialog .x12-stop { background: #991b1b }
    #x12-manual-dialog [hidden] { display: none }
  `;
  document.head.append(style);
  const dialog = document.createElement('dialog');
  dialog.id = 'x12-manual-dialog';
  const title = document.createElement('h2');
  const stage = document.createElement('p');
  stage.setAttribute('role', 'status');
  const detail = document.createElement('p');
  const footer = document.createElement('footer');
  const close = button('Close');
  const stop = button('Stop', 'x12-stop');
  const accept = button('Start', 'x12-primary');
  footer.append(close, stop, accept);
  dialog.append(title, stage, detail, footer);
  document.body.append(dialog);
  dialog.addEventListener('cancel', event => event.preventDefault());

  function open(action, tool) {
    currentId = null;
    intent = {action, tool};
    error = '';
    renderDialog();
    dialog.showModal();
  }

  function job() {
    return currentId && status.job?.id === currentId ? status.job : null;
  }

  function renderDialog() {
    if (!intent) return;
    const active = job();
    const running = !!currentId && (!active || active.phase === 'running');
    const recovery = intent.action === 'recover';
    title.textContent = recovery ? 'Reset AUX tool state' : `${intent.label || intent.action} T${intent.tool}`;
    stage.textContent = active?.stage || (running ? 'Checking printer and racks.' : recovery
      ? 'Confirm every AUX head is seated in its dock, both racks are UP and the carriage is clear.'
      : 'Cold tool change. Clear the carriage and dock travel area before starting.');
    const frame = active?.print_frame;
    const readback = frame?.verified
      ? `T${frame.tool} → ${frame.extruder}, USB ${frame.usb_slot}. XYZ: ${frame.applied_xyz_mm.map(v => v.toFixed(5)).join(', ')} mm.`
      : frame?.error ? `Offset check: ${frame.error}` : '';
    const message = error || readback || (active?.needs_release ? 'Inspect the docks and open Reset AUX.' : '');
    detail.hidden = !message;
    detail.textContent = message;
    close.hidden = running;
    close.disabled = posting;
    stop.hidden = !running;
    stop.disabled = posting;
    accept.hidden = running ? !active?.confirmation : !!active;
    accept.disabled = posting;
    accept.textContent = active?.confirmation ? 'Confirm' : recovery ? 'Confirm reset' : 'Start';
  }

  async function send(value) {
    if (posting) return;
    posting = true;
    error = '';
    renderDialog();
    try {
      const reply = await fetch(commandUrl, {
        method: 'POST', headers: {...headers, 'Content-Type': 'application/json'},
        body: JSON.stringify(value), signal: AbortSignal.timeout(5000),
      });
      const data = await reply.json();
      if (!reply.ok || !data.accepted) throw new Error(data.error || 'Request was refused.');
      if (value.action === 'manual_recover') dialog.close();
    } catch (err) {
      error = String(err.message || err);
      if (value.action === 'manual_start' && !job()) {
        // An explicit failure can be dismissed. The worker requires this UI's lease.
        currentId = null;
      }
    } finally {
      posting = false;
      lastPoll = 0;
      renderDialog();
    }
  }

  close.addEventListener('click', () => dialog.close());
  stop.addEventListener('click', () => send({action: 'stop'}));
  accept.addEventListener('click', () => {
    if (job()?.confirmation) {
      send({action: 'confirm', confirmation: job().confirmation});
    } else if (!currentId && intent.action === 'recover') {
      send({action: 'manual_recover', clear: true});
    } else if (!currentId) {
      currentId = id();
      send({action: 'manual_start', operation: intent.action, tool: intent.tool, id: currentId});
    }
  });

  const attach = button('Attach', 'attach-button');
  const detach = button('Detach', 'detach-button');
  attach.addEventListener('click', () => {
    open('attach', Number(attach.dataset.tool));
    intent.label = attach.textContent;
    renderDialog();
  });
  detach.addEventListener('click', () => detach.dataset.recover === 'yes'
    ? open('recover') : open('detach', Number(detach.dataset.tool)));

  function renderActions(page, group) {
    const selected = page?.querySelector('.manager-tool.selected .manager-id');
    const tool = Number(selected?.textContent.trim().replace(/^T/, ''));
    const mounted = status.mounted || status.stock;
    const recovery = status.state === 'recovery' || status.state === 'active' || status.job?.needs_release;
    const use = !!group && (tool >= 5 || status.mounted || recovery);
    if (!use || originalGroup !== group) {
      if (originalGroup) {
        originalGroup.hidden = false;
        delete originalGroup.dataset.x12Original;
      }
      installedGroup?.remove();
      originalGroup = null;
      installedGroup = null;
    }
    if (use && !installedGroup) {
      originalGroup = group;
      installedGroup = document.createElement('div');
      installedGroup.className = 'tool-action-group';
      installedGroup.dataset.x12Manual = '';
      installedGroup.append(attach, detach);
      group.after(installedGroup);
      group.dataset.x12Original = '';
      group.hidden = true;
    }
    if (!page) return;
    for (const tile of page.querySelectorAll('.manager-tool')) {
      tile.toggleAttribute('data-x12-mounted', !!status.mounted &&
        tile.querySelector('.manager-id')?.textContent.trim() === 'T' + status.mounted);
    }
    if (!use) return;
    const available = status.available && !status.busy;
    const offline = selected?.closest('.manager-tool')?.classList.contains('offline');
    attach.dataset.tool = tool;
    const label = mounted ? 'Swap' : 'Attach';
    if (attach.textContent !== label) attach.textContent = label;
    attach.title = status.error || 'Attach or swap the selected tool';
    attach.disabled = !available || recovery || !tool || offline || mounted === tool ||
      (status.armed && !status.mounted) || (!status.ready && !status.needs_home);
    detach.dataset.tool = tool;
    detach.dataset.recover = recovery ? 'yes' : 'no';
    const detachLabel = recovery ? 'Reset AUX' : 'Detach';
    if (detach.textContent !== detachLabel) detach.textContent = detachLabel;
    detach.disabled = !available || (!recovery && status.mounted !== tool);
  }

  async function refresh(page, group) {
    reading = true;
    lastPoll = performance.now();
    try {
      const reply = await fetch(statusUrl, {headers, cache: 'no-store', signal: AbortSignal.timeout(950)});
      if (!reply.ok) throw new Error('Toolheads status is unavailable.');
      status = await reply.json();
    } catch (err) {
      status = {...status, available: false, error: String(err.message || err)};
    } finally {
      reading = false;
      renderActions(page, group?.isConnected ? group : null);
      if (dialog.open) renderDialog();
    }
  }

  setInterval(() => {
    const page = document.querySelector('.toolheads-page:not(.fixed-dock-test)');
    const group = page?.querySelector('.tool-action-group:not([data-x12-manual]) .attach-button')
      ?.closest('.tool-action-group');
    renderActions(page, group);
    if ((group || dialog.open) && !reading && performance.now() - lastPoll >= (dialog.open ? 240 : 1200)) {
      void refresh(page, group);
    }
  }, 100);
})();
