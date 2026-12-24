import { useCallback, useEffect, useRef, useState } from 'react'

type State = {
  schema: number; live: boolean; allowed: boolean; busy: boolean; reason: string; homed_axes: string | null; printer_ready: boolean
  job: { id: string | null; phase: string; error: string | null }
}
type Session = { stopped: boolean; pending: boolean; controller: AbortController | null; last: number }

export function useHome(active: boolean) {
  const [state, setState] = useState<State | null>(null)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const session = useRef<Session | null>(null)
  const seenFailure = useRef<string | null>(null)
  const [fresh, setFresh] = useState(false)

  const read = useCallback(async (current: Session) => {
    if (current.stopped || current.pending) return
    current.pending = true
    const controller = new AbortController()
    current.controller = controller
    const timer = window.setTimeout(() => controller.abort(), 3000)
    try {
      const response = await fetch('/api/u1x8/home', { cache: 'no-store', signal: controller.signal })
      const value: State = await response.json()
      if (!response.ok) throw new Error((value as unknown as { error?: string }).error || 'Home unavailable')
      if (value.schema !== 1 || value.live !== true || typeof value.allowed !== 'boolean'
          || typeof value.busy !== 'boolean' || typeof value.reason !== 'string' || typeof value.printer_ready !== 'boolean'
          || (value.homed_axes !== null && typeof value.homed_axes !== 'string') || !value.job
          || !['idle', 'accepted', 'running', 'complete', 'failed'].includes(value.job.phase)) {
        throw new Error('Unexpected Home status')
      }
      if (current.stopped || session.current !== current) return
      current.last = performance.now()
      setState(value); setFresh(true)
      if (value.job.phase === 'failed' && value.job.id && seenFailure.current !== value.job.id) {
        seenFailure.current = value.job.id
        setError(value.job.error || 'Home failed; check the printer before retrying')
      }
    } catch {
      if (!current.stopped && session.current === current) { setState(null); setFresh(false) }
    } finally {
      window.clearTimeout(timer)
      if (session.current === current) { current.pending = false; current.controller = null }
    }
  }, [])

  useEffect(() => {
    if (!active) { setFresh(false); return }
    const current: Session = { stopped: false, pending: false, controller: null, last: 0 }
    session.current = current
    const refresh = () => { if (document.visibilityState === 'visible') void read(current) }
    refresh()
    const timer = window.setInterval(refresh, 1500)
    const stale = window.setInterval(() => {
      if (performance.now() - current.last > 5000) setFresh(false)
    }, 500)
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      current.stopped = true; current.controller?.abort()
      window.clearInterval(timer); window.clearInterval(stale)
      window.removeEventListener('focus', refresh)
      document.removeEventListener('visibilitychange', refresh)
      if (session.current === current) session.current = null
    }
  }, [active, read])

  const start = useCallback(async () => {
    const current = session.current
    if (!active || !current || current.stopped || sending || !fresh || !state?.allowed || state.busy) return
    setSending(true); setError(null)
    const controller = new AbortController()
    const timer = window.setTimeout(() => controller.abort(), 6000)
    try {
      const response = await fetch('/api/u1x8/home', {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-U1X8-Action': 'home' },
        body: JSON.stringify({ action: 'home' }), signal: controller.signal,
      })
      const value = await response.json()
      if (!response.ok || value.accepted !== true) throw new Error(value.error || 'Home was not accepted')
      if (!current.stopped && session.current === current) {
        setState(previous => previous ? { ...previous, allowed: false, busy: true,
          reason: 'Homing XYZ', job: { id: value.id, phase: 'accepted', error: null } } : null)
      }
    } catch (cause) {
      if (!current.stopped && session.current === current) setError(cause instanceof Error ? cause.message : 'Home response unavailable; check printer state before retrying')
    } finally {
      window.clearTimeout(timer)
      if (!current.stopped && session.current === current) { setSending(false); void read(current) }
      else setSending(false)
    }
  }, [active, fresh, read, sending, state])

  const busy = sending || state?.busy === true
  const disabled = !active || !fresh || !state?.printer_ready || !state.allowed || busy
  const axesValid = ['x', 'y', 'z'].every(axis => state?.homed_axes?.includes(axis))
  const label = busy ? 'HOMING XYZ' : !fresh || !state || !state.printer_ready ? 'HOME UNAVAILABLE' : !state.allowed ? 'HOME LOCKED' : state.job.phase === 'complete' && axesValid ? 'XYZ HOMED' : 'MOTION'
  return { start, disabled, busy, label, reason: state?.reason || 'Waiting for current printer status', error, dismiss: () => setError(null) }
}
