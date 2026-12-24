import { useCallback, useEffect, useRef, useState } from 'react'

type Direction = 'X-' | 'X+' | 'Y-' | 'Y+'
type Action = { action: 'jog'; direction: Direction; distance: number }
  | { action: 'extrude' | 'retract'; tool_id: number; distance: number; speed: number }
type State = {
  schema: number; live: boolean; busy: boolean; attached_id: number | null
  jog_allowed: Record<string, Record<Direction, boolean>>; extrude_allowed: boolean[]
  jog_reason: string; extrude_reason: string; position?: number[] | null
  job: { id: string | null; phase: string; error: string | null; action?: Action }
}
type Session = { stopped: boolean; pending: boolean; controller: AbortController | null; last: number }
const directions: Direction[] = ['X-', 'X+', 'Y-', 'Y+']

export function useManualMotion(active: boolean) {
  const [state, setState] = useState<State | null>(null)
  const [sending, setSending] = useState(false)
  const [fresh, setFresh] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const session = useRef<Session | null>(null)
  const inFlight = useRef(false)
  const seenFailure = useRef<string | null>(null)

  const read = useCallback(async (current: Session) => {
    if (current.stopped || current.pending || inFlight.current) return
    current.pending = true
    const controller = new AbortController()
    current.controller = controller
    const timer = window.setTimeout(() => controller.abort(), 2500)
    try {
      const response = await fetch('/api/u1x8/motion', { cache: 'no-store', signal: controller.signal })
      const value: State = await response.json()
      if (!response.ok || value.schema !== 1 || value.live !== true || typeof value.busy !== 'boolean'
        || (value.attached_id !== null && (!Number.isInteger(value.attached_id) || value.attached_id < 0 || value.attached_id > 3))
        || !Array.isArray(value.extrude_allowed) || value.extrude_allowed.length !== 8
        || value.extrude_allowed.some(v => typeof v !== 'boolean')
        || ![0.1, 1, 10, 100].every(d => directions.every(k => typeof value.jog_allowed?.[d.toFixed(1)]?.[k] === 'boolean'))
        || typeof value.jog_reason !== 'string' || typeof value.extrude_reason !== 'string'
        || !value.job || !['idle', 'accepted', 'running', 'complete', 'failed'].includes(value.job.phase)) {
        throw new Error('Manual movement status unavailable')
      }
      if (current.stopped || session.current !== current || inFlight.current) return
      current.last = performance.now()
      setState(value); setFresh(true)
      if (value.job.phase === 'failed' && value.job.id && seenFailure.current !== value.job.id) {
        seenFailure.current = value.job.id
        setError(value.job.error || 'Movement failed; check the printer before retrying')
      }
    } catch {
      if (!current.stopped && session.current === current && !inFlight.current) { setState(null); setFresh(false) }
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
    const timer = window.setInterval(refresh, 750)
    const stale = window.setInterval(() => {
      if (performance.now() - current.last > 4000) setFresh(false)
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

  const busy = sending || state?.busy === true
  const usable = active && fresh && !!state && !busy
  const jogDisabled = (direction: Direction, distance: number) => !usable || state?.jog_allowed[distance.toFixed(1)]?.[direction] !== true
  const extrudeDisabled = (toolId: number) => !usable || state?.extrude_allowed[toolId] !== true

  const start = async (action: Action) => {
    const current = session.current
    if (inFlight.current || !current || current.stopped
      || (action.action === 'jog' ? jogDisabled(action.direction, action.distance) : extrudeDisabled(action.tool_id))) return
    inFlight.current = true
    current.controller?.abort()
    setSending(true); setError(null)
    const controller = new AbortController()
    const timer = window.setTimeout(() => controller.abort(), 6000)
    try {
      const response = await fetch('/api/u1x8/motion', {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-U1X8-Action': 'motion' },
        body: JSON.stringify(action), signal: controller.signal,
      })
      const value = await response.json()
      if (!response.ok || value.accepted !== true || typeof value.id !== 'string') {
        throw new Error(value.error || 'Movement was not accepted')
      }
      if (!current.stopped && session.current === current) {
        setState(previous => previous ? { ...previous, busy: true,
          job: { id: value.id, phase: 'accepted', error: null, action } } : null)
      }
    } catch (cause) {
      if (!current.stopped && session.current === current) {
        setFresh(false)
        setError(cause instanceof Error && cause.name !== 'AbortError' ? cause.message
          : 'Movement response unavailable; check printer state before retrying. Nothing is retried automatically.')
      }
    } finally {
      window.clearTimeout(timer)
      inFlight.current = false; setSending(false)
      if (!current.stopped && session.current === current) void read(current)
    }
  }

  const extrusionLabel = (toolId: number) => !fresh || !state ? 'UNAVAILABLE' : busy ? 'MOVING'
    : state.extrude_allowed[toolId] ? 'FILAMENT'
    : state.attached_id !== null && state.attached_id !== toolId ? `SELECT T${state.attached_id + 1}`
    : state.extrude_reason.startsWith('Heat ') ? 'HEAT TOOL' : 'LOCKED'
  return {
    position: fresh && Array.isArray(state?.position) ? state.position : null,
    busy, error, dismiss: () => setError(null), jogDisabled, extrudeDisabled, extrusionLabel,
    jogReason: state?.jog_reason || 'Waiting for current printer status',
    extrudeReason: state?.extrude_reason || 'Waiting for current printer status',
    jog: (direction: Direction, distance: number) => start({ action: 'jog', direction, distance }),
    extrude: (action: 'extrude' | 'retract', tool_id: number, distance: number, speed: number) =>
      start({ action, tool_id, distance, speed }),
  }
}
