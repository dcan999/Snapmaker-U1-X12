import { type ReactNode, useEffect, useState } from 'react'
import { DockToolchangeTest } from './DockToolchangeTest'
import './CanDockControls.css'

type Dock = 2 | 3
type SingleSide = 'left' | 'right'
type Side = SingleSide | 'both'
type Page = 'menu' | 'motion' | 'toolchange'
type Action = 'probe' | 'jog_up' | 'jog_down' | 'go_up' | 'go_down'
  | 'home_level' | 'clear_stall' | 'release_xy' | 'home_xy' | 'stop'
type Profile = { travel: number; speed: number; accel: number }
type Setting = 'speed' | 'accel'
type Reference = { cw: boolean; up: number; down?: number | null; ppm: number }
type Drive = {
  position: number
  ppm: number
  flags: number
}
type Result = {
  error?: string
  outcome?: string
  travel_mm?: Partial<Record<SingleSide, number>>
  motion_s?: number
  side: Side
  max_delta_mm?: number
  parked?: boolean
}
type DockStatus = {
  drives: Partial<Record<SingleSide, Drive>>
  references: Partial<Record<SingleSide, Reference>>
  results: Partial<Record<Side | 'dock', Result>>
}
type Snapshot = {
  available: boolean
  busy: boolean
  active: { action: string; stage: string } | null
  docks: Record<Dock, DockStatus>
}

const route = '/api/u1x12/can-dock'
const docks = [2, 3] as const
const singleSides = ['left', 'right'] as const
const sides = [...singleSides, 'both'] as const
const nodeIds = { 2: { left: 7, right: 8 }, 3: { left: 5, right: 6 } } as const
const profiles: Record<Dock, Profile> = {
  2: { travel: 1, speed: 10, accel: 100 },
  3: { travel: 1, speed: 10, accel: 100 },
}
const jogSteps = [.1, 1, 5, 10, 25, 50, 100]
const motionSpeeds = [10, 50, 100, 300, 600, 700, 800]
const motionRamps = [5, 100, 500, 1000, 2500, 3200]
const trimSpeeds = [.5, 1, 2, 3, 5]
const trimRamps = [5, 10, 20, 50, 100, 120]

function requestId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('')
}

function responseError(error: unknown, timeout: string) {
  if (!(error instanceof Error)) return String(error)
  return error.name === 'AbortError' ? timeout : error.message
}

function Button({ children, onClick, disabled, className }: {
  children: ReactNode
  onClick: () => void
  disabled?: boolean
  className?: string
}) {
  return <button type="button" onClick={onClick} disabled={disabled} className={className}>{children}</button>
}

function SettingPicker({ label, current, values, onPick, onClose, disabled, format }: {
  label: string
  current: number
  values: number[]
  onPick: (value: number) => void
  onClose: () => void
  disabled: boolean
  format: (value: number) => string
}) {
  return <div className="can-dock-picker-backdrop" onClick={event => {
    if (event.target === event.currentTarget) onClose()
  }}>
    <div className="can-dock-picker" role="dialog" aria-modal="true" aria-labelledby="can-dock-picker-heading"
      onKeyDown={event => { if (event.key === 'Escape') onClose() }}>
      <header className="can-dock-picker-header">
        <h3 id="can-dock-picker-heading">{label}</h3>
        <Button onClick={onClose}>Cancel</Button>
      </header>
      <div className="can-dock-picker-values">
        {values.map(value => <button key={value} type="button" disabled={disabled} autoFocus={value === current}
          aria-pressed={value === current} onClick={() => onPick(value)}>{format(value)}</button>)}
      </div>
    </div>
  </div>
}

function Confirmation({ children, checked, disabled, onChange }: {
  children: ReactNode
  checked: boolean
  disabled: boolean
  onChange: (checked: boolean) => void
}) {
  return <label className="can-dock-check">
    <input type="checkbox" checked={checked} disabled={disabled} onChange={event => onChange(event.target.checked)} />
    {children}
  </label>
}

export function CanDockControls({ onBack }: { onBack: () => void }) {
  const [page, setPage] = useState<Page>('menu')
  const [dock, setDock] = useState<Dock>(2)
  const [side, setSide] = useState<Side>('left')
  const [clear, setClear] = useState(false)
  const [separate, setSeparate] = useState(false)
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [networkError, setNetworkError] = useState('')
  const [actionError, setActionError] = useState('')
  const [sending, setSending] = useState(false)
  const [client] = useState(requestId)
  const [profile, setProfile] = useState(profiles[2])
  const [editing, setEditing] = useState<Setting | null>(null)
  const [confirmHome, setConfirmHome] = useState(false)
  const active = snapshot?.active
  const current = snapshot?.docks?.[dock]
  const busy = page === 'motion' && (sending || !!snapshot?.busy)
  const disabled = busy || !snapshot?.available || !!networkError
  const motionBlocked = disabled || !clear || (side !== 'both' && !separate)
  const headers = { 'X-U1X8-Action': 'can-dock', 'X-U1X8-Client': client }

  useEffect(() => {
    if (page !== 'motion') return
    let alive = true
    let timer: number | undefined
    let request: AbortController | undefined

    async function read() {
      const controller = new AbortController()
      request = controller
      const timeout = window.setTimeout(() => controller.abort(), 800)
      try {
        const response = await fetch(route, {
          cache: 'no-store',
          headers: { 'X-U1X8-Action': 'can-dock', 'X-U1X8-Client': client },
          signal: controller.signal,
        })
        if (!response.ok) throw new Error('Open the managed touchscreen.')
        const state: Snapshot = await response.json()
        if (alive) {
          setSnapshot(state)
          setNetworkError('')
        }
      } catch (error) {
        if (alive) setNetworkError(responseError(error, 'Touchscreen status timed out.'))
      } finally {
        window.clearTimeout(timeout)
        if (alive) timer = window.setTimeout(read, 180)
      }
    }

    void read()
    return () => {
      alive = false
      window.clearTimeout(timer)
      request?.abort()
    }
  }, [client, page])

  function changeSelection(number: Dock, target: Side) {
    setDock(number)
    setSide(target)
    setProfile(profiles[number])
    setActionError('')
    setClear(false)
    setSeparate(false)
  }

  function open(which: Page, number: Dock) {
    changeSelection(number, 'left')
    setNetworkError('')
    setEditing(null)
    setConfirmHome(false)
    setPage(which)
  }

  function changeProfile(name: keyof Profile, value: number) {
    const next = { ...profile, [name]: value }
    profiles[dock] = next
    setProfile(next)
    if (next.travel > profile.travel) setClear(false)
  }

  const carriageActionActive = active?.action === 'release_xy' || active?.action === 'home_xy'

  async function send(action: Action, frontClear = false) {
    const stop = action === 'stop'
    if (stop ? !active || carriageActionActive : disabled || editing) return
    setActionError('')
    if (!stop) setSending(true)

    const value: Record<string, string | number | boolean> = { action, id: requestId(), client }
    if (!stop) {
      const jog = action === 'jog_up' || action === 'jog_down'
      Object.assign(value, { dock, side: jog ? side : 'both', down_cw: 'left' })
      if (action === 'home_xy') value.clear = frontClear
      if (action === 'home_level') value.clear = clear
      if (jog || action === 'go_up' || action === 'go_down') {
        Object.assign(value, { clear, speed: profile.speed, accel: profile.accel })
        if (jog) {
          value.travel = profile.travel
          if (side !== 'both') value.separate = separate
        }
      }
    }

    const request = new AbortController()
    const timeout = window.setTimeout(() => request.abort(), 1800)
    try {
      const response = await fetch(route, {
        method: 'POST',
        headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify(value),
        signal: request.signal,
      })
      const result = await response.json()
      if (!response.ok) throw new Error(result.error || 'Dock request failed.')
      if (action === 'release_xy' || action === 'home_xy') setClear(false)
      const refresh = await fetch(route, { headers, cache: 'no-store', signal: request.signal })
      if (refresh.ok) setSnapshot(await refresh.json())
    } catch (error) {
      setActionError(responseError(error, 'Command response timed out. Check the movement status.'))
    } finally {
      window.clearTimeout(timeout)
      if (!stop) setSending(false)
    }
  }

  if (page === 'toolchange') return <DockToolchangeTest onBack={() => setPage('menu')} makeId={requestId} speeds={motionSpeeds} ramps={motionRamps} />

  const header = <header className="can-dock-header">
    <Button onClick={page === 'menu' ? onBack : () => setPage('menu')} disabled={busy}>‹ Back</Button>
    <h2>{page === 'menu' ? 'CAN Dock Controls' : `Dock ${dock} · DOWN Left CW`}</h2>
    {page !== 'menu' && <Button onClick={() => void send('stop')} disabled={!active || carriageActionActive} className="can-dock-stop">STOP</Button>}
  </header>

  if (page === 'menu') return <section className="can-dock-page">
    {header}
    <div className="can-dock-menu">
      {docks.map(number => <Button key={number} onClick={() => open('motion', number)}>
        Dock {number} · UP / DOWN
      </Button>)}
      <Button onClick={() => setPage('toolchange')}>Toolchange Test</Button>
    </div>
  </section>

  const result = current?.results?.dock
  const detail = result?.error || result?.outcome
  const stats = result?.travel_mm && Object.entries(result.travel_mm).map(([tag, mm]) =>
    `${tag === 'left' ? 'L' : 'R'} ${mm.toFixed(3)} mm`).join(' · ')
  const finish = result && detail && [
    detail, stats, result.motion_s != null && `${result.motion_s.toFixed(3)} s`,
    result.side === 'both' && result.max_delta_mm != null && `Δ max ${result.max_delta_mm.toFixed(2)} mm`,
    result.parked && 'parked',
  ].filter(Boolean).join(' · ')
  const directionMatches = (tag: Side) =>
    tag !== 'both' && current?.references?.[tag]?.cw === (tag === 'left')
  const pairedEndpoints = singleSides.every(tag => current?.references?.[tag]?.down != null && directionMatches(tag))
  const soloTooFast = side !== 'both' && (profile.speed > 5 || profile.accel > 120)
  const message = active ? active.stage : actionError || networkError ||
    (soloTooFast ? 'Single-side jogs need at most 5 mm/s and 120 mm/s².' : finish) ||
    'Run Home/Level to set UP PARK and DOWN.'
  const status = <div role="status" title={message}
    className={`can-dock-status${actionError || networkError || result?.error ? ' can-dock-error' : ''}`}>{message}</div>
  const selectSide = (choices: readonly Side[]) => <div className="can-dock-tabs" aria-label="Side">
    {choices.map(tag => <button key={tag} type="button" aria-pressed={side === tag} disabled={busy}
      onClick={() => changeSelection(dock, tag)}>{tag === 'both' ? 'Both' : tag === 'left' ? 'Left' : 'Right'}</button>)}
  </div>

  const fields: Record<Setting, [string, number[]]> = {
    speed: ['Speed (mm/s)', side === 'both' ? motionSpeeds : trimSpeeds],
    accel: ['Accel (mm/s²)', side === 'both' ? motionRamps : trimRamps],
  }
  const field = (setting: Setting) => {
    const [label] = fields[setting]
    const value = profile[setting]
    return <div key={setting} className="can-dock-field">
      <span>{label}</span>
      <button type="button" disabled={busy} className="can-dock-field-value"
        aria-label={`${label}, ${value}`} aria-haspopup="dialog" aria-expanded={editing === setting}
        onClick={() => setEditing(setting)}>{value}<span aria-hidden="true">▾</span></button>
    </div>
  }
  const picker = editing && !active && <SettingPicker
    label={fields[editing][0]} current={profile[editing]} values={fields[editing][1]}
    onPick={value => {
      if (busy) return
      changeProfile(editing, value)
      setEditing(null)
    }}
    onClose={() => setEditing(null)} disabled={busy} format={String} />
  const stalled = Object.values(current?.drives ?? {}).some(drive => drive.flags & 0x08)

  return <section className="can-dock-page">
    {header}
    <div className="can-dock-pair">
      {singleSides.map(tag => {
        const drive = current?.drives?.[tag]
        const reference = current?.references?.[tag]
        const span = reference?.down != null ? Math.abs(reference.down - reference.up) / reference.ppm : null
        return <div key={tag} className="can-dock-readout">
          <strong>{tag === 'left' ? 'Left' : 'Right'} · node {nodeIds[dock][tag]}</strong>
          <span>{drive ? `${drive.position} pulses` : 'Check drive'}</span>
          <small>{directionMatches(tag) ? span === null ? 'UP set' : `UP + DOWN · ${span.toFixed(2)} mm` : 'Home/Level required'}</small>
        </div>
      })}
    </div>
    <div className="can-dock-row">
      {selectSide(sides)}
      <span style={{ display: 'flex', gap: 5 }}>
        <Button onClick={() => void send('release_xy')} disabled={disabled}>Release carriage</Button>
        <Button onClick={() => setConfirmHome(true)} disabled={disabled}>Home XY Only</Button>
      </span>
    </div>
    {confirmHome && <div className="can-dock-picker-backdrop">
      <div className="can-dock-picker" role="dialog" aria-modal="true" aria-labelledby="can-dock-home-heading">
        <h3 id="can-dock-home-heading">Home XY Only</h3>
        <p className="can-dock-note">Confirm at least 30 mm of downward bed travel and a clear path to the front-left corner.</p>
        <div className="can-dock-actions">
          <Button onClick={() => setConfirmHome(false)}>Cancel</Button>
          <Button onClick={() => { setConfirmHome(false); void send('home_xy', true) }}
            disabled={disabled} className="can-dock-primary">Path clear. Home XY</Button>
        </div>
      </div>
    </div>}
    <div className="can-dock-fields">
      <div className="can-dock-field can-dock-step-field">
        <span>Jog step (mm)</span>
        <div className="can-dock-steps" role="group" aria-label="Jog step in millimeters">
          {jogSteps.map(step => <button key={step} type="button" disabled={busy} aria-pressed={profile.travel === step}
            onClick={() => changeProfile('travel', step)}>{step}</button>)}
        </div>
      </div>
      {field('speed')}{field('accel')}
    </div>
    <div className="can-dock-row">
      <Confirmation checked={clear} disabled={busy} onChange={setClear}>Path clear &amp; supported</Confirmation>
      <Confirmation checked={separate} disabled={busy} onChange={setSeparate}>Carriages uncoupled</Confirmation>
    </div>
    <div className="can-dock-actions">
      <Button onClick={() => void send('probe')} disabled={disabled}>Check drives</Button>
      {stalled && <Button onClick={() => void send('clear_stall')} disabled={disabled}>Clear stall</Button>}
      <Button onClick={() => void send('jog_up')} disabled={motionBlocked || soloTooFast}>Jog UP {profile.travel} mm</Button>
      <Button onClick={() => void send('jog_down')} disabled={motionBlocked || soloTooFast}>Jog DOWN {profile.travel} mm</Button>
    </div>
    <div className="can-dock-actions">
      <Button onClick={() => void send('home_level')} disabled={disabled || !clear}>Home/Level</Button>
      <Button onClick={() => void send('go_up')} disabled={!pairedEndpoints || disabled || !clear} className="can-dock-primary">Go UP</Button>
      <Button onClick={() => void send('go_down')} disabled={!pairedEndpoints || disabled || !clear} className="can-dock-primary">Go DOWN</Button>
    </div>
    {status}{picker}
  </section>
}
