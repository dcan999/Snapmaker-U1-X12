import { useCallback, useEffect, useRef, useState } from 'react'

type State = {
  schema: number; live: boolean; verified: boolean; attached_id: number | null; busy: boolean; reason: string; attach_allowed: boolean[]; detach_allowed: boolean[]
  simulated_id?: number | null; bench_armed?: boolean
  fixture_mode?: 'fixed_down' | 'raised_dry_run' | null; test_speed_mm_s?: number | null
  test_speed_scale?: number | null; test_clear_y?: number | null
  test_accel_mode?: 'stock' | 'capped' | null; test_accel_mm_s2?: number | null; test_queued?: boolean | null
  prepare_allowed?: boolean; disarm_allowed?: boolean
  job: { id: string | null; phase: string; error: string | null; action?: string; tool_id?: number }
}
type Session = { stopped: boolean; pending: boolean; controller: AbortController | null; last: number }

export function useToolChange(active: boolean) {
  const [state, setState] = useState<State | null>(null)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const session = useRef<Session | null>(null)
  const seenFailure = useRef<string | null>(null)
  const [fresh, setFresh] = useState(false)
  const [fixedFixture, setFixedFixture] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [stopConfirmed, setStopConfirmed] = useState(false)

  const read = useCallback(async (current: Session) => {
    if (current.stopped || current.pending) return
    current.pending = true
    const controller = new AbortController()
    current.controller = controller
    const timer = window.setTimeout(() => controller.abort(), 3000)
    try {
      const response = await fetch('/api/u1x8/tools', { cache: 'no-store', signal: controller.signal })
      const value: State = await response.json()
      if (!response.ok) throw new Error((value as unknown as { error?: string }).error || 'Tool change unavailable')
      if (value.schema !== 1 || value.live !== true || typeof value.verified !== 'boolean'
          || typeof value.busy !== 'boolean' || typeof value.reason !== 'string'
          || (value.attached_id !== null && (!Number.isInteger(value.attached_id) || value.attached_id < 0 || value.attached_id > 3))
          || (value.bench_armed !== undefined && typeof value.bench_armed !== 'boolean')
          || (value.fixture_mode != null && !['fixed_down', 'raised_dry_run'].includes(value.fixture_mode))
          || (value.test_speed_scale != null && (!Number.isFinite(value.test_speed_scale) || value.test_speed_scale <= 0 || value.test_speed_scale > 1))
          || (value.test_clear_y != null && (!Number.isFinite(value.test_clear_y) || value.test_clear_y < 0))
          || (value.test_accel_mode != null && !['stock', 'capped'].includes(value.test_accel_mode))
          || (value.test_accel_mm_s2 != null && (!Number.isFinite(value.test_accel_mm_s2) || value.test_accel_mm_s2 <= 0))
          || (value.test_queued != null && typeof value.test_queued !== 'boolean')
          || (value.prepare_allowed !== undefined && typeof value.prepare_allowed !== 'boolean')
          || (value.disarm_allowed !== undefined && typeof value.disarm_allowed !== 'boolean')
          || (value.simulated_id != null && (!Number.isInteger(value.simulated_id) || value.simulated_id < 4 || value.simulated_id > 7 || value.attached_id !== null || value.bench_armed !== true))
          || !Array.isArray(value.attach_allowed) || !Array.isArray(value.detach_allowed)
          || value.attach_allowed.length !== 8 || value.detach_allowed.length !== 8
          || [...value.attach_allowed, ...value.detach_allowed].some(item => typeof item !== 'boolean') || !value.job
          || !['idle', 'accepted', 'running', 'complete', 'failed'].includes(value.job.phase)) {
        throw new Error('Unexpected tool status')
      }
      if (current.stopped || session.current !== current) return
      current.last = performance.now()
      setState(value); setFresh(true)
      if (value.fixture_mode != null) setFixedFixture(value.fixture_mode === 'fixed_down')
      if (value.job.phase === 'failed' && value.job.id && seenFailure.current !== value.job.id) {
        seenFailure.current = value.job.id
        setError(value.job.error || 'Tool change failed; check the printer before retrying')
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

  const start = useCallback(async (action: 'attach' | 'detach' | 'prepare' | 'disarm', toolId: number) => {
    const current = session.current
    if (!active || !current || current.stopped || sending || stopping || !fresh || !state?.verified || state.busy) return
    const permitted = action === 'prepare' ? toolId === -1 && state.prepare_allowed === true
      : action === 'disarm' ? toolId === -1 && state.disarm_allowed === true
      : Number.isInteger(toolId) && toolId >= 0 && toolId <= 7 && !(fixedFixture && toolId < 4)
        && state[action === 'attach' ? 'attach_allowed' : 'detach_allowed'][toolId]
    if (!permitted) return
    setSending(true); setError(null); setStopConfirmed(false)
    const controller = new AbortController()
    const timer = window.setTimeout(() => controller.abort(), 6000)
    try {
      const response = await fetch('/api/u1x8/tools', {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-U1X8-Action': 'toolchange' },
        body: JSON.stringify({ action, tool_id: toolId }), signal: controller.signal,
      })
      const value = await response.json()
      if (!response.ok || value.accepted !== true) throw new Error(value.error || 'Tool change was not accepted')
      if (!current.stopped && session.current === current) {
        setState(previous => previous ? { ...previous, attach_allowed: Array(8).fill(false), detach_allowed: Array(8).fill(false), busy: true,
          reason: 'Changing toolhead', job: { id: value.id, phase: 'accepted', error: null, action, tool_id: toolId } } : null)
      }
    } catch (cause) {
      if (!current.stopped && session.current === current) setError(cause instanceof Error ? cause.message : 'Tool response unavailable; check printer state before retrying')
    } finally {
      window.clearTimeout(timer)
      if (!current.stopped && session.current === current) { setSending(false); void read(current) }
      else setSending(false)
    }
  }, [active, fresh, read, sending, state, stopping, fixedFixture])

  const stop = useCallback(async () => {
    if (!active || !fixedFixture || stopping) return
    setStopping(true); setStopConfirmed(false)
    const controller = new AbortController()
    const timer = window.setTimeout(() => controller.abort(), 6000)
    try {
      const response = await fetch('/api/u1x8/tools', {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-U1X8-Action': 'toolchange' },
        body: JSON.stringify({ action: 'stop', tool_id: -1 }), signal: controller.signal,
      })
      const value = await response.json()
      if (!response.ok || value.stopped !== true) throw new Error(value.error || 'Stop was not confirmed')
      setStopConfirmed(true)
      setError('Motion stopped. Klipper is shut down. Inspect the carriage and tools before restarting.')
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Stop was not confirmed; check the machine immediately')
    } finally {
      window.clearTimeout(timer); setStopping(false)
      if (session.current) void read(session.current)
    }
  }, [active, fixedFixture, read, stopping])

  const busy = sending || stopping || state?.busy === true
  const available = active && fresh && state?.verified === true && !busy
  const allowed = (action: 'attach' | 'detach', toolId: number) => available && toolId >= 0 && toolId < 8
    && !(fixedFixture && toolId < 4)
    && state?.[action === 'attach' ? 'attach_allowed' : 'detach_allowed'][toolId] === true
  return { start, stop, stopping, stopConfirmed, busy, allowed, fixedFixture,
    prepareAllowed: available && state?.prepare_allowed === true,
    disarmAllowed: available && state?.disarm_allowed === true,
    testSpeed: state?.test_speed_mm_s, testScale: state?.test_speed_scale, testClearY: state?.test_clear_y,
    testAccel: state?.test_accel_mm_s2, testAccelMode: state?.test_accel_mode, testQueued: state?.test_queued,
    verified: active && fresh && state?.verified === true,
    attached: active && fresh && state?.verified && state.attached_id !== null ? state.attached_id + 1 : null,
    simulated: active && fresh && state?.verified && state.simulated_id != null ? state.simulated_id + 1 : null,
    benchArmed: active && fresh && state?.verified && state.bench_armed === true,
    pendingAction: state?.job.action, reason: state?.reason || 'Waiting for current native tool status', error, dismiss: () => setError(null) }
}
