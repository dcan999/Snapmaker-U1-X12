import { useCallback, useEffect, useRef, useState } from 'react'

type Action = 'pause' | 'resume' | 'cancel'
type Snapshot = {
  schema: number; live: boolean; connected: boolean; state: string; label: string
  job_token: string | null; filename: string; progress: number | null
  elapsed: number | null; remaining: number | null; speed_percent: number | null
  current_layer: number | null; total_layer: number | null; thumbnail: string | null
  message: string; busy: boolean; actions: Record<Action, boolean>
  operation: { id: string | null; phase: string; error: string | null; action?: Action }
}
type Session = { stopped: boolean; reading: boolean; controller: AbortController | null; last: number }
const numeric = (v: unknown) => v === null || (typeof v === 'number' && Number.isFinite(v))
const clockNow = () => new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })

export function usePrintJob() {
  const [state, setState] = useState<Snapshot | null>(null)
  const [fresh, setFresh] = useState(false)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [clock, setClock] = useState(clockNow)
  const session = useRef<Session | null>(null)
  const writing = useRef(false)
  const seenFailure = useRef<string | null>(null)
  const read = useCallback(async (s: Session) => {
    if (s.stopped || s.reading) return
    s.reading = true
    const controller = new AbortController(); s.controller = controller
    const timeout = window.setTimeout(() => controller.abort(), 4000)
    try {
      const response = await fetch('/api/u1x8/job', { cache: 'no-store', signal: controller.signal })
      const value: Snapshot = await response.json()
      if (!response.ok || value.schema !== 1 || typeof value.live !== 'boolean' || typeof value.connected !== 'boolean'
        || typeof value.state !== 'string' || typeof value.label !== 'string' || typeof value.filename !== 'string'
        || (value.job_token !== null && !/^[a-f0-9]{32}$/.test(value.job_token))
        || ![value.progress, value.elapsed, value.remaining, value.speed_percent, value.current_layer, value.total_layer].every(numeric)
        || (value.thumbnail !== null && !/^\/api\/u1x8\/job\/thumbnail\?key=[a-f0-9]{64}$/.test(value.thumbnail))
        || typeof value.message !== 'string' || typeof value.busy !== 'boolean'
        || !['pause', 'resume', 'cancel'].every(a => typeof value.actions?.[a as Action] === 'boolean')
        || !value.operation || !['idle', 'accepted', 'running', 'complete', 'failed'].includes(value.operation.phase)) {
        throw new Error('Live print status unavailable')
      }
      if (s.stopped || session.current !== s) return
      s.last = performance.now(); setState(value); setFresh(true)
      if (value.operation.phase === 'failed' && value.operation.id && seenFailure.current !== value.operation.id) {
        seenFailure.current = value.operation.id
        setError(value.operation.error || 'Native print action failed; check the printer')
      }
    } catch {
      if (!s.stopped && session.current === s) { setFresh(false); setState(null) }
    } finally {
      window.clearTimeout(timeout); s.reading = false; s.controller = null
    }
  }, [])

  useEffect(() => {
    const s: Session = { stopped: false, reading: false, controller: null, last: 0 }
    session.current = s
    const refresh = () => { if (document.visibilityState === 'visible') void read(s) }
    refresh()
    const interval = window.setInterval(refresh, 1000)
    const stale = window.setInterval(() => {
      setClock(clockNow())
      if (performance.now() - s.last > 5000) setFresh(false)
    }, 500)
    window.addEventListener('focus', refresh); document.addEventListener('visibilitychange', refresh)
    return () => {
      s.stopped = true; s.controller?.abort()
      window.clearInterval(interval); window.clearInterval(stale)
      window.removeEventListener('focus', refresh); document.removeEventListener('visibilitychange', refresh)
      if (session.current === s) session.current = null
    }
  }, [read])

  const usable = fresh && state?.live === true && state.connected && !sending && !state.busy
  const allowed = (action: Action) => usable && state?.actions[action] === true
  const start = async (action: Action, token: string | null) => {
    const s = session.current
    if (!s || s.stopped || writing.current || !allowed(action) || token === null || token !== state?.job_token) return false
    writing.current = true; setSending(true); setError(null)
    const controller = new AbortController(); const timeout = window.setTimeout(() => controller.abort(), 6000)
    try {
      const response = await fetch('/api/u1x8/job', {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-U1X8-Action': 'print-action' },
        body: JSON.stringify({ action, job_token: token }), signal: controller.signal,
      })
      const value = await response.json()
      if (!response.ok || value.accepted !== true || typeof value.id !== 'string') {
        throw new Error(value.error || 'Native print action was not accepted')
      }
      setState(previous => previous ? { ...previous, busy: true,
        operation: { id: value.id, phase: 'accepted', error: null, action } } : null)
      return true
    } catch (cause) {
      setError(cause instanceof Error && cause.name !== 'AbortError' ? cause.message
        : 'Print response unavailable; inspect live status before retrying. Nothing is retried automatically.')
      return false
    } finally {
      window.clearTimeout(timeout); writing.current = false; setSending(false)
      if (!s.stopped && session.current === s) void read(s)
    }
  }
  const snapshot = fresh ? state : null
  return { snapshot, clock, error, allowed, start, dismiss: () => setError(null),
    busy: sending || snapshot?.busy === true, label: snapshot?.label ?? 'Unavailable' }
}

export function duration(seconds: number | null | undefined) {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '—'
  const minutes = Math.floor(seconds / 60)
  return `${Math.floor(minutes / 60).toString().padStart(2, '0')}:${(minutes % 60).toString().padStart(2, '0')}`
}
