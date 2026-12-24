import { useEffect, useRef, useState } from 'react'
import './DockPower.css'

type Channel = {
  live: boolean
  voltage_v: number | null
  current_a: number | null
  power_w: number | null
  peak_a: number | null
  min_a: number | null
  min_v: number | null
  max_v: number | null
  consumed_wh: number
  returned_wh: number
  net_wh: number
}

type Snapshot = {
  revision: 1
  state: 'live' | 'partial' | 'unavailable' | 'disabled'
  reason?: string | null
  sample_hz?: number
  dock2?: Channel
  dock3?: Channel
  combined?: Channel
}

const route = '/api/u1x12/power'
const headers = { 'X-U1X8-Action': 'dock-power' }
const refreshMs = 200
const labels: Record<Snapshot['state'], string> = {
  live: 'Live', partial: 'One dock offline', unavailable: 'Unavailable', disabled: 'Not configured',
}
const unavailable: Snapshot = { revision: 1, state: 'unavailable', reason: 'Power status unavailable' }

function useDockPower() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  useEffect(() => {
    let timer: number | undefined
    let request: AbortController | undefined

    function cancelRead() {
      window.clearTimeout(timer)
      request?.abort()
      request = undefined
    }

    async function read() {
      if (request || document.hidden) return
      const current = new AbortController()
      request = current
      const began = performance.now()
      const deadline = window.setTimeout(() => current.abort(), 900)
      try {
        const response = await fetch(route, { headers, cache: 'no-store', signal: current.signal })
        const data = await response.json() as Snapshot
        if (!response.ok || data.revision !== 1 || !Object.prototype.hasOwnProperty.call(labels, data.state)) {
          throw new Error('Unexpected power status')
        }
        if (request === current) setSnapshot(data)
      } catch {
        if (request === current) setSnapshot(unavailable)
      } finally {
        window.clearTimeout(deadline)
        if (request === current) {
          request = undefined
          timer = window.setTimeout(() => { void read() }, Math.max(0, refreshMs - (performance.now() - began)))
        }
      }
    }

    function visibilityChanged() {
      cancelRead()
      setSnapshot(null)
      if (!document.hidden) void read()
    }
    void read()
    document.addEventListener('visibilitychange', visibilityChanged)
    return () => {
      document.removeEventListener('visibilitychange', visibilityChanged)
      cancelRead()
    }
  }, [])
  return snapshot
}

function display(value: number | null | undefined, digits = 2) {
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : '—'
}

const metrics: readonly { label: string; value: (channel?: Channel) => string }[] = [
  { label: 'Bus voltage (V)', value: c => display(c?.live ? c.voltage_v : null) },
  { label: 'Current (A)', value: c => display(c?.live ? c.current_a : null) },
  { label: 'Power (W)', value: c => display(c?.live ? c.power_w : null, 1) },
  { label: 'Peak current (A)', value: c => display(c?.peak_a) },
  { label: 'Min current (A)', value: c => display(c?.min_a) },
  { label: 'Min / max (V)', value: c => c?.min_v != null && c.max_v != null ? `${display(c.min_v)} / ${display(c.max_v)}` : '—' },
  { label: 'Consumed (Wh)', value: c => display(c?.consumed_wh, 3) },
  { label: 'Returned (Wh)', value: c => display(c?.returned_wh, 3) },
  { label: 'Net energy (Wh)', value: c => display(c?.net_wh, 3) },
]

export function DockPower({ onBack }: { onBack: () => void }) {
  const snapshot = useDockPower()
  const [resetState, setResetState] = useState<'idle' | 'sending' | 'success' | 'error'>('idle')
  const resetRequest = useRef<AbortController | null>(null)
  const online = snapshot?.state === 'live' || snapshot?.state === 'partial'
  useEffect(() => () => { resetRequest.current?.abort(); resetRequest.current = null }, [])

  async function resetPeaks() {
    if (!online || resetRequest.current) return
    const request = new AbortController()
    resetRequest.current = request
    const deadline = window.setTimeout(() => request.abort(), 2500)
    setResetState('sending')
    try {
      const response = await fetch(`${route}/reset-peaks`, { method: 'POST', headers, signal: request.signal })
      if (!response.ok) throw new Error('Peak reset failed')
      if (resetRequest.current === request) setResetState('success')
    } catch {
      if (resetRequest.current === request) setResetState('error')
    } finally {
      window.clearTimeout(deadline)
      if (resetRequest.current === request) resetRequest.current = null
    }
  }

  return <section className="dock-power-page" aria-label="Dock power monitoring">
    <header className="dock-power-header">
      <button onClick={onBack}>Back</button>
      <h1>Dock Power</h1>
      <span className="dock-power-state" data-state={snapshot?.state} role="status">
        {snapshot ? labels[snapshot.state] : 'Connecting'}
        {snapshot?.sample_hz && online ? ` · ${snapshot.sample_hz} Hz` : ''}
      </span>
    </header>
    <table aria-label="Dock power measurements">
      <thead><tr><th scope="col">Measurement</th><th scope="col">Dock 2</th><th scope="col">Dock 3</th><th scope="col">Combined</th></tr></thead>
      <tbody>
        {metrics.map(({ label, value }) => <tr key={label}>
          <th scope="row">{label}</th>
          <td>{value(snapshot?.dock2)}</td><td>{value(snapshot?.dock3)}</td><td>{value(snapshot?.combined)}</td>
        </tr>)}
      </tbody>
    </table>
    <footer className="dock-power-footer">
      <span role="status">{!online && snapshot?.reason ? snapshot.reason
        : resetState === 'error' ? 'Peak reset not confirmed'
        : resetState === 'success' ? 'Peaks cleared' : snapshot?.reason}</span>
      <button onClick={() => { void resetPeaks() }} disabled={!online || resetState === 'sending'}>
        {resetState === 'sending' ? 'Resetting…' : 'Reset peaks'}
      </button>
    </footer>
  </section>
}
