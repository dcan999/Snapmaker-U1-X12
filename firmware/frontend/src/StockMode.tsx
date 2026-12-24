import { useEffect, useState } from 'react'
import './StockMode.css'

type Mode = 'stock' | 'aux-test'
type ModeStatus = {
  mode: Mode | null
  blocked: string | null
  busy: boolean
  target: Mode | null
  error: string | null
}

const api = '/api/u1x12/stock-mode'
const modeName = (mode: Mode) => mode === 'stock' ? 'Stock Mode' : 'AUX Test Mode'

export function StockMode({ onBack }: { onBack: () => void }) {
  const [snapshot, setSnapshot] = useState<ModeStatus | null>(null)
  const [readError, setReadError] = useState('')
  const [submitError, setSubmitError] = useState('')
  const [pending, setPending] = useState<{ from: Mode; to: Mode } | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const [sending, setSending] = useState(false)
  const source = readError ? null : snapshot?.mode
  const busy = sending || snapshot?.busy === true
  const blocked = readError || snapshot?.blocked
  const controlDisabled = !source || busy || !!blocked
  const target = source === 'stock' ? 'aux-test' : 'stock'

  useEffect(() => {
    if (sending) return
    let stopped = false
    let timer: number | undefined
    let controller: AbortController | undefined
    async function poll() {
      const request = new AbortController()
      controller = request
      const limit = window.setTimeout(() => request.abort(), 5000)
      try {
        const response = await fetch(api, { cache: 'no-store', signal: request.signal })
        const value = await response.json()
        if (!response.ok) throw new Error(value.error || 'Mode status unavailable.')
        if (!stopped) {
          setSnapshot(value)
          setReadError('')
        }
      } catch {
        if (!stopped) setReadError('Mode status unavailable. Check that the U1 is ready.')
      } finally {
        window.clearTimeout(limit)
        if (!stopped) timer = window.setTimeout(poll, 1000)
      }
    }
    void poll()
    return () => {
      stopped = true
      window.clearTimeout(timer)
      controller?.abort()
    }
  }, [sending])

  function cancel() {
    setPending(null)
    setConfirmed(false)
  }

  async function apply() {
    if (!confirmed || !pending || pending.from !== source || controlDisabled) return
    setSending(true)
    setSubmitError('')
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 5000)
    try {
      const response = await fetch(api, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-U1X8-Action': 'stock-mode' },
        body: JSON.stringify({ mode: pending.to, from_mode: pending.from, confirmed: true }),
        signal: controller.signal,
      })
      const value = await response.json()
      if (!response.ok || value.accepted !== true) throw new Error(value.error || 'Mode switch unavailable.')
      setSnapshot(previous => previous && ({ ...previous, busy: true, target: pending.to, error: null }))
      cancel()
    } catch (error) {
      setSubmitError(error instanceof Error
        ? error.name === 'AbortError' ? 'Switch response timed out. Check the active mode.' : error.message
        : String(error))
    } finally {
      window.clearTimeout(timeout)
      setSending(false)
    }
  }

  const switching = sending ? pending?.to : snapshot?.busy && snapshot.target
  const modeLabel = switching ? `Switching to ${modeName(switching)}`
    : source ? `${modeName(source)} active` : 'Mode unconfirmed'
  const detail = switching ? 'Waiting for Klipper to restart and report ready.'
    : source === 'stock' ? 'Normal homing and stock tool changes'
      : source === 'aux-test' ? 'Fixed-down guard active for dock testing'
        : blocked || 'Checking Klipper and the fixture guard…'
  const error = submitError || snapshot?.error || (source && blocked)

  return <section className="stock-mode-page" aria-label="Stock Mode settings">
    <header className="stock-mode-header">
      <button onClick={onBack} disabled={busy}>‹ Back</button>
      <h1>Stock Mode</h1>
    </header>
    <div className="stock-mode-status">
      <div role="status"><strong>{modeLabel}</strong><span>{detail}</span></div>
      <button role="switch" aria-label="Stock Mode" aria-checked={source === 'stock'}
        disabled={controlDisabled || !!pending} className="stock-mode-switch" onClick={() => {
          if (!source) return
          setSubmitError('')
          setPending({ from: source, to: target })
        }}>
        <span>{source ? source === 'stock' ? 'ON' : 'OFF' : '—'}</span><i aria-hidden="true" />
      </button>
    </div>
    {pending && !snapshot?.busy ? <div className="stock-mode-confirm">
      <strong>Switch to {modeName(pending.to)}?</strong>
      <label>
        <input type="checkbox" checked={confirmed} disabled={busy} onChange={event => setConfirmed(event.target.checked)} />
        {pending.to === 'stock'
          ? 'Both AUX dock locations are clear of stock travel. Any raised docks are mechanically secured.'
          : 'The carriage is clear of the AUX dock area. I will set up the test fixture after the guard is active.'}
      </label>
      <div className="stock-mode-actions">
        <button onClick={cancel} disabled={busy}>Cancel</button>
        <button onClick={() => void apply()} disabled={!confirmed || controlDisabled || pending.from !== source}>
          Confirm and restart
        </button>
      </div>
    </div> : !busy && <p>{source === 'stock'
      ? 'For a normal print, slice with the stock U1 profile and toolheads T1–T4.'
      : 'Switch on for stock printing after clearing the full stock homing and tool-change path.'}</p>}
    {error && <p className="stock-mode-message" role="alert">{error}</p>}
  </section>
}
