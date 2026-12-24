import { Children, type ReactNode, useEffect, useState } from 'react'

type Bank = 2 | 3
type Point = 'seat_y' | 'clear_y' | 'first_x'
type Geometry = Record<Point, number | null>
type Tab = 'Test' | 'Wipe Test' | 'Wrap Test' | 'Setup' | 'Checks'
type ToolField = 'First' | 'Second' | 'Third'
type Job = {
  phase: 'running' | 'complete' | 'failed'
  stage: string
  confirmation: string | null
  confirmation_kind: 'home_xy' | 'cold_wipe' | null
  needs_release: boolean
  source: number
  target: number
  third?: number | null
  percent: number
  wrapping?: boolean
  cold_wipe?: boolean
  overlap?: boolean
  sweeps?: number
}
type Status = {
  available: boolean
  busy: boolean
  job: Job | null
  dock_setup: Record<Bank, Geometry>
  dock_taught: Record<Bank, boolean>
}
type Presets = { id: string; clear: boolean; percent: number; lift_speed: number; lift_accel: number }
type Command =
  | ({ action: 'start'; source: number; target: number; third?: number; overlap?: boolean; wipe?: boolean } & Presets)
  | ({ action: 'wrap_start' } & Presets)
  | { action: 'dock_setup'; dock: Bank; point: Point; value?: number }
  | { action: 'confirm'; confirmation: string }
  | { action: 'stop' }
  | { action: 'release'; clear: true }

const route = '/api/u1x12/dock2-swap'
const tabs: Tab[] = ['Test', 'Wipe Test', 'Wrap Test', 'Setup', 'Checks']
const percents = [10, 25, 50, 75, 100]
const toolGroups = [
  ['Stock', [1, 2, 3, 4]],
  ['Dock 2', [5, 6, 7, 8]],
  ['Dock 3', [9, 10, 11, 12]],
] as const
const firstTool = { 2: 5, 3: 9 } as const
const wipeRearMargin = 6
const bankOf = (tool: number): Bank | null => tool < 5 ? null : tool < 9 ? 2 : 3

function Options<T extends string | number>({ values, selected, label = String, onSelect }: {
  values: readonly T[]
  selected: T
  label?: (value: T) => string
  onSelect: (value: T) => void
}) {
  return <div className="can-dock-actions">
    {values.map(value => <button key={value} type="button" aria-pressed={selected === value}
      onClick={() => onSelect(value)}>{label(value)}</button>)}
  </div>
}

function Stepper({ title, unit, value, values, onChange, disabled }: {
  title: string
  unit: string
  value: number
  values: readonly number[]
  onChange: (value: number) => void
  disabled: boolean
}) {
  const index = values.indexOf(value)
  return <div className="can-dock-row" style={{ display: 'grid', gridTemplateColumns: 'minmax(0,1fr) 42px 110px 42px' }}>
    <span className="can-dock-note">{title}</span>
    <button type="button" aria-label={`Decrease ${title}`} disabled={disabled || index <= 0}
      onClick={() => onChange(values[index - 1])}>−</button>
    <output style={{ textAlign: 'center', fontVariantNumeric: 'tabular-nums' }}>{value} {unit}</output>
    <button type="button" aria-label={`Increase ${title}`} disabled={disabled || index >= values.length - 1}
      onClick={() => onChange(values[index + 1])}>+</button>
  </div>
}

function Notice({ children, error }: { children: string; error?: boolean }) {
  return <div role="status" title={children} className={`can-dock-status${error ? ' can-dock-error' : ''}`}
    style={{ flexShrink: 0, display: '-webkit-box', WebkitBoxOrient: 'vertical', WebkitLineClamp: 2, overflow: 'hidden' }}>
    {children}
  </div>
}

export function DockToolchangeTest({ onBack, makeId, speeds, ramps }: {
  onBack: () => void
  makeId: () => string
  speeds: readonly number[]
  ramps: readonly number[]
}) {
  const [client] = useState(makeId)
  const [state, setState] = useState<Status | null>(null)
  const [source, setSource] = useState(5)
  const [target, setTarget] = useState(6)
  const [third, setThird] = useState<number | null>(null)
  const [wipeTool, setWipeTool] = useState(5)
  const [overlap, setOverlap] = useState(false)
  const [picking, setPicking] = useState<ToolField | null>(null)
  const [percent, setPercent] = useState(10)
  const [liftSpeed, setLiftSpeed] = useState(10)
  const [liftAccel, setLiftAccel] = useState(100)
  const [clear, setClear] = useState(false)
  const [teach, setTeach] = useState<Point | 'dock' | null>(null)
  const [bank, setBank] = useState<Bank>(2)
  const [draft, setDraft] = useState(0)
  const [sending, setSending] = useState(false)
  const [offline, setOffline] = useState(false)
  const [error, setError] = useState('')
  const [recover, setRecover] = useState(false)
  const [released, setReleased] = useState(false)
  const [tab, setTab] = useState<Tab>('Test')

  useEffect(() => {
    let alive = true
    let timer: number | undefined
    let request: AbortController | undefined
    async function read() {
      const controller = new AbortController()
      request = controller
      const timeout = window.setTimeout(() => controller.abort(), 800)
      try {
        const response = await fetch(route, {
          headers: { 'X-U1X8-Action': 'dock2-swap', 'X-U1X8-Client': client },
          cache: 'no-store', signal: controller.signal,
        })
        if (!response.ok) throw new Error('Test status unavailable.')
        const value: Status = await response.json()
        if (alive) { setState(value); setOffline(false) }
      } catch {
        if (alive) setOffline(true)
      } finally {
        window.clearTimeout(timeout)
        if (alive) timer = window.setTimeout(read, 200)
      }
    }
    void read()
    return () => { alive = false; window.clearTimeout(timer); request?.abort() }
  }, [client])

  async function submit(command: Command) {
    if (sending && command.action !== 'stop') return
    setError('')
    setSending(true)
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 5000)
    try {
      const response = await fetch(route, {
        method: 'POST',
        headers: { 'X-U1X8-Action': 'dock2-swap', 'X-U1X8-Client': client, 'Content-Type': 'application/json' },
        body: JSON.stringify(command), signal: controller.signal,
      })
      const result = await response.json()
      if (!response.ok || result.accepted !== true) throw new Error(result.error || 'Test request failed.')
      if (command.action === 'dock_setup') setTeach('dock')
      if (command.action === 'start' || command.action === 'wrap_start' || command.action === 'release') {
        setClear(false)
        setReleased(command.action === 'release')
      }
      if (command.action === 'release') setRecover(false)
    } catch (cause) {
      setError(cause instanceof Error && cause.name !== 'AbortError'
        ? cause.message : 'Check the live test status before retrying.')
    } finally {
      window.clearTimeout(timeout)
      setSending(false)
    }
  }

  const job = state?.job
  const running = job?.phase === 'running'
  const homeToken = job?.confirmation_kind === 'home_xy' ? job.confirmation : null
  const wipeToken = job?.confirmation_kind === 'cold_wipe' ? job.confirmation : null
  const disabled = sending || offline || !state?.available || !!state?.busy
  const message = error || (offline ? 'Touchscreen connection unavailable.' : '')
  const geometry = state?.dock_setup
  const selected = geometry?.[bank]
  const validY = (number: Bank) => {
    const setup = geometry?.[number]
    return setup?.clear_y != null && setup.seat_y != null
      && Number.isFinite(setup.clear_y) && Number.isFinite(setup.seat_y) && setup.clear_y < setup.seat_y
  }
  const sequence = [source, target, ...(third === null ? [] : [third])]
  const sequenceBanks = sequence.map(bankOf)
  const crossDockPair = sequenceBanks.some((dock, index) =>
    (dock === 2 && sequenceBanks[index + 1] === 3) || (dock === 3 && sequenceBanks[index + 1] === 2))
  const banks = [...new Set(sequence.map(bankOf).filter((number): number is Bank => number !== null))]
  const missingDock = banks.find(number => !state?.dock_taught[number])
  const missingGeometry = banks.find(number => !validY(number))
  const missingX = banks.find(number => !Number.isFinite(geometry?.[number].first_x))
  const repeated = source === target || target === third
  const canStart = !disabled && !missingDock && !missingGeometry && !missingX && clear
    && !repeated && !job?.needs_release
  const recoveryHint = released && !clear ? 'Test lock released. Check clearance to enable Start.' : ''
  const controlHint = sending ? 'Waiting for the touchscreen request.'
    : !state ? 'Reading toolchange status.'
    : !state.available ? 'Open the managed touchscreen.'
    : state.busy ? 'Wait for the current printer or dock action.'
    : job?.needs_release ? `Release test lock in Recovery. ${job.stage}`
    : ''
  const matchingJob = !job?.wrapping && !job?.cold_wipe && job?.source === source && job?.target === target
    && (job?.third ?? null) === third

  function closeEditor() {
    setPicking(null)
    setTeach(teach && teach !== 'dock' ? 'dock' : null)
    setRecover(false)
    setClear(false)
  }
  function openRecovery() {
    setRecover(true)
    setClear(false)
  }
  const btn = (label: string, action: () => void, locked = false, className?: string) =>
    <button type="button" onClick={action} disabled={locked} className={className}>{label}</button>
  const row = (...children: ReactNode[]) => <div className="can-dock-actions">{Children.toArray(children)}</div>
  const footer = (children: ReactNode) => <div style={{ marginTop: 'auto' }}>{children}</div>
  const note = (children: ReactNode) => <div className="can-dock-note">{children}</div>
  const check = (caption: string) => <label className="can-dock-check" style={{ whiteSpace: 'normal' }}>
    <input type="checkbox" checked={clear} onChange={event => setClear(event.target.checked)} />{caption}
  </label>
  const carriage = <div className="can-dock-row">
    <span className="can-dock-note">Carriage</span>
    <div style={{ flex: 1 }}><Options values={percents} selected={percent}
      label={value => `${value}%`} onSelect={setPercent} /></div>
  </div>
  const requestPresets = (): Presets => ({
    id: makeId(), clear, percent, lift_speed: liftSpeed, lift_accel: liftAccel,
  })
  const networkNotice = message && <Notice error>{message}</Notice>

  let content: ReactNode
  if (running) {
    content = <>
      {note(job.wrapping ? `T7 ↔ T8 · ${job.sweeps} sweeps complete`
        : job.cold_wipe ? `T${job.source} cold wipe`
        : [job.source, job.target, job.third].filter(tool => tool != null).map(tool => `T${tool}`).join(' → '))}
      {note(`${job.percent}% of stock carriage speed${job.overlap ? ' · lift overlap' : ''}`)}
      <Notice>{job.stage}</Notice>
      {networkNotice}
      {homeToken && footer(row(btn('Home X/Y', () => void submit({ action: 'confirm', confirmation: homeToken }),
        sending || offline, 'can-dock-primary')))}
      {wipeToken && footer(row(btn('Hands clear · Run wipe',
        () => void submit({ action: 'confirm', confirmation: wipeToken }),
        sending || offline, 'can-dock-primary')))}
    </>
  } else if (recover) {
    content = <>
      {note('Inspect the head, carriage and docks before releasing the test lock for manual recovery.')}
      {check('Ready for manual recovery')}
      {networkNotice}
      {footer(row(btn('Cancel', closeEditor), btn('Release test lock',
        () => void submit({ action: 'release', clear: true }), disabled || !clear, 'can-dock-primary')))}
    </>
  } else if (picking) {
    const selection = { First: source, Second: target, Third: third }
    const select = { First: setSource, Second: setTarget, Third: setThird }
    content = <>
      {note(`Select ${picking.toLowerCase()} tool`)}
      {toolGroups.map(([title, tools]) => <div key={title} style={{ display: 'grid', gap: 3 }}>
        {note(title)}
        <Options values={tools} selected={selection[picking] ?? 0} label={tool => `T${tool}`}
          onSelect={tool => {
            select[picking](tool)
            setPicking(null)
            setClear(false)
            setOverlap(false)
          }} />
      </div>)}
      {picking === 'Third' && row(btn('Use two tools', () => { setThird(null); closeEditor() }))}
    </>
  } else if (teach === 'dock') {
    const field = (label: string, point: Point, initial = 0) =>
      btn(`${label} ${selected?.[point]?.toFixed(2) ?? '—'}`, () => {
        setDraft(selected?.[point] ?? initial)
        setTeach(point)
      }, disabled || (point === 'first_x' && !Number.isFinite(selected?.seat_y)))
    content = <>
      {row(field('Pick Y', 'seat_y'), field('Safe Y', 'clear_y'))}
      {row(field(`T${firstTool[bank]} X`, 'first_x', bank === 2 ? 33.2 : 35))}
      {networkNotice}
    </>
  } else if (teach) {
    const axis = teach === 'first_x' ? 'X' : 'Y'
    const descriptions: Record<Point, string> = {
      seat_y: 'Pick Y at the insertion position before the side latch.',
      clear_y: 'Safe Y with the carriage and PTFE clear of the lift.',
      first_x: `T${firstTool[bank]} X at Pick Y before the side latch. The other three use stock spacing.`,
    }
    const save = (value?: number) => void submit({ action: 'dock_setup', dock: bank, point: teach, value })
    const nudge = (offset: number) => btn(offset > 0 ? `+${offset}` : `−${Math.abs(offset)}`,
      () => setDraft(previous => previous + offset), disabled)
    content = <>
      {note(descriptions[teach])}
      {row(...[-25, -1, -.1].map(nudge), <strong style={{ alignSelf: 'center', whiteSpace: 'nowrap' }}>
        {axis} {draft.toFixed(2)}</strong>, ...[.1, 1, 25].map(nudge))}
      {networkNotice}
      {footer(row(btn(`Save ${axis}`, () => save(Number(draft.toFixed(3))), disabled),
        btn(`Capture current ${axis}`, () => save(), disabled)))}
    </>
  } else if (tab === 'Wipe Test') {
    const wipeBank: Bank = wipeTool < 9 ? 2 : 3
    const setup = geometry?.[wipeBank]
    const ready = !!state?.dock_taught[wipeBank] && validY(wipeBank) && Number.isFinite(setup?.first_x)
    const result = job?.cold_wipe && job.source === wipeTool && !released ? job.stage : ''
    const hint = ready ? `Cold wipe · rear limit Y${((setup?.seat_y ?? 0) - wipeRearMargin).toFixed(2)}`
      : `Home Dock ${wipeBank} and teach Pick Y, Safe Y and T${firstTool[wipeBank]} X.`
    const chooseTool = (value: number) => { setWipeTool(value); setClear(false) }
    content = <>
      <Options values={toolGroups[1][1]} selected={wipeTool} label={tool => `T${tool}`} onSelect={chooseTool} />
      <Options values={toolGroups[2][1]} selected={wipeTool} label={tool => `T${tool}`} onSelect={chooseTool} />
      {check('Both docks UP. Bed and PTFE clear. Nozzle cold.')}
      <Notice error={!!message || !!job?.needs_release || (!!result && job?.phase === 'failed')}>
        {message || controlHint || (ready && recoveryHint) || result || hint}
      </Notice>
      {footer(row(btn('Start wipe test', () => void submit({
        action: 'start', source: wipeTool, target: wipeTool, wipe: true, ...requestPresets(), percent: 100,
      }), disabled || !ready || !clear || !!job?.needs_release, 'can-dock-primary'),
      btn('Recovery', openRecovery, disabled)))}
    </>
  } else if (tab === 'Wrap Test') {
    const ready = !!state?.dock_taught[2] && validY(2) && Number.isFinite(geometry?.[2].first_x)
    const hint = ready ? `Auto-stage for Dock 2 at Y${geometry?.[2].clear_y} · heater targets at 0`
      : 'Home Dock 2 and set its Pick Y, Safe Y and T5 X.'
    content = <>
      {note('T7 and T8 alternate cold bed sweeps with both docks UP.')}
      {carriage}
      {note(`Lift ${liftSpeed} mm/s · ${liftAccel} mm/s². Adjust in Setup.`)}
      {check('Both docks UP. Bed and PTFE clear. T7 and T8 seated.')}
      <Notice error={!!message || !!job?.needs_release || (!released && !!job?.wrapping && job.phase === 'failed')}>
        {message || controlHint || (ready && recoveryHint) || (!released && job?.wrapping && job.stage) || hint}
      </Notice>
      {footer(row(btn('Start wrapping test', () => void submit({ action: 'wrap_start', ...requestPresets() }),
        disabled || !ready || !clear || !!job?.needs_release, 'can-dock-primary'),
      btn('Recovery', openRecovery, disabled)))}
    </>
  } else if (tab === 'Setup') {
    content = <>
      <Stepper title="Lift speed" unit="mm/s" value={liftSpeed} values={speeds} onChange={setLiftSpeed} disabled={disabled} />
      <Stepper title="Lift acceleration" unit="mm/s²" value={liftAccel} values={ramps} onChange={setLiftAccel} disabled={disabled} />
      {row(...([2, 3] as const).map(number => btn(`Dock ${number} setup`, () => {
        setBank(number)
        setTeach('dock')
      }, disabled)))}
      {networkNotice}
      {footer(row(btn('Test lock recovery', openRecovery, disabled)))}
    </>
  } else if (tab === 'Checks') {
    content = <>
      <strong>Checked at Start</strong>
      {note('Idle printer, heater targets at 0. Taught docks verified UP. Selected AUX positions saved. Stock sensors agree.')}
      {note('If X/Y needs homing, the test asks before lowering the bed and homing X/Y.')}
      <strong>Confirm before motion</strong>
      {note('Both docks UP, bed and PTFE clear. AUX heads seated, carriage free of AUX tools, and measured positions verified.')}
      {note('The carriage moves forward as needed to each dock’s staging position.')}
      {note('Each selected tool sweeps the bed with both docks UP before it parks.')}
      {networkNotice}
    </>
  } else {
    const setupHint = repeated ? 'Select different tools in consecutive slots.'
      : missingDock ? `Run Dock ${missingDock} Home/Level.`
      : missingGeometry ? `Set Dock ${missingGeometry} Pick Y and Safe Y in Setup.`
      : missingX ? `Set T${firstTool[missingX]} X in Setup.`
      : ''
    const firstBank = bankOf(source)
    const hint = firstBank === null ? 'Auto-stage for the stock dock · heater targets at 0'
      : `Auto-stage for Dock ${firstBank} at Y${geometry?.[firstBank].clear_y} · heater targets at 0`
    const showJob = matchingJob && !released
    const previousStatus = showJob && job?.stage
    content = <>
      {row(btn(`1st · T${source}`, () => setPicking('First'), disabled),
        btn(`2nd · T${target}`, () => setPicking('Second'), disabled),
        btn(third === null ? '3rd · Add' : `3rd · T${third}`, () => setPicking('Third'), disabled))}
      {carriage}
      {crossDockPair && <label className="can-dock-check">
        <input type="checkbox" checked={overlap} onChange={event => {
          setOverlap(event.target.checked)
          setClear(false)
        }} />
        Overlap lifts on Dock 2 ↔ Dock 3 swaps
      </label>}
      {check('Both docks UP. Bed and PTFE clear. All AUX heads seated.')}
      <Notice error={!!message || !!job?.needs_release
        || (!controlHint && !setupHint && !recoveryHint && showJob && job?.phase === 'failed')}>
        {message || controlHint || setupHint || recoveryHint || previousStatus || hint}
      </Notice>
      {footer(row(btn('Start test', () => void submit({ action: 'start', source, target,
        ...(third === null ? {} : { third }), ...(crossDockPair && overlap ? { overlap: true } : {}),
        ...requestPresets() }), !canStart, 'can-dock-primary'),
      btn('Recovery', openRecovery, disabled)))}
    </>
  }

  return <section className="can-dock-page" style={{ overflow: 'hidden', minHeight: 0 }}>
    <header className="can-dock-header">
      {btn('‹ Back', teach || recover || picking ? closeEditor : onBack, running || sending)}
      <h2>{teach ? `Dock ${bank} setup` : 'Toolchange Test'}</h2>
      {running && btn(homeToken ? 'Cancel' : 'STOP', () => void submit({ action: 'stop' }), false, 'can-dock-stop')}
    </header>
    {!running && !recover && !teach && !picking && <Options values={tabs} selected={tab}
      onSelect={value => { setClear(false); setTab(value) }} />}
    <div style={{ display: 'flex', flex: '1 1 0', minHeight: 0, flexDirection: 'column', gap: 4 }}>
      {content}
    </div>
  </section>
}
