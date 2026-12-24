import { useCallback, useEffect, useRef, useState } from 'react'

type Tool = { tool_id: number; object: string; temperature: number | null; target: number | null
  min_target: number | null; max_target: number | null; set_allowed: boolean; off_allowed: boolean; reason: string }
type Snapshot = { schema: number; live: boolean; unit: string; tools: Tool[]; busy: boolean
  job: { id: string | null; phase: string; error: string | null } }
type Session = { stopped: boolean; reading: boolean; controller: AbortController | null; last: number }
const names = ['extruder', ...Array.from({ length: 11 }, (_, i) => `extruder${i + 1}`)]
const numeric = (value: unknown) => value === null || (typeof value === 'number' && Number.isFinite(value))

export function useNozzles(active: boolean) {
  const [state, setState] = useState<Snapshot | null>(null)
  const [fresh, setFresh] = useState(false)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const session = useRef<Session | null>(null)
  const writing = useRef(false)
  const read = useCallback(async (s: Session): Promise<Snapshot | null> => {
    if (s.stopped || s.reading) return null
    s.reading = true
    const controller = new AbortController(); s.controller = controller
    const timer = window.setTimeout(() => controller.abort(), 7000)
    try {
      const response = await fetch('/api/u1x8/nozzles', { cache: 'no-store', signal: controller.signal })
      const value: Snapshot = await response.json()
      if (!response.ok || value.schema !== 1 || value.live !== true || value.unit !== 'celsius'
        || !Array.isArray(value.tools) || value.tools.length !== 12 || typeof value.busy !== 'boolean'
        || value.tools.some((t, i) => !t || t.tool_id !== i || t.object !== names[i]
          || ![t.temperature, t.target, t.min_target, t.max_target].every(numeric)
          || typeof t.set_allowed !== 'boolean' || typeof t.off_allowed !== 'boolean' || typeof t.reason !== 'string')
        || !value.job || !['idle', 'accepted', 'running', 'complete', 'failed'].includes(value.job.phase)) {
        throw new Error('Nozzle status unavailable')
      }
      if (s.stopped || session.current !== s) return null
      s.last = performance.now(); setState(value); setFresh(true)
      return value
    } catch {
      if (!s.stopped && session.current === s) { setFresh(false); setState(null) }
      return null
    } finally {
      window.clearTimeout(timer); s.reading = false; s.controller = null
    }
  }, [])

  useEffect(() => {
    if (!active) { setFresh(false); return }
    const s: Session = { stopped: false, reading: false, controller: null, last: 0 }
    session.current = s
    const refresh = () => { if (document.visibilityState === 'visible') void read(s) }
    refresh()
    const timer = window.setInterval(refresh, 1500)
    const stale = window.setInterval(() => { if (performance.now() - s.last > 5000) setFresh(false) }, 500)
    window.addEventListener('focus', refresh); document.addEventListener('visibilitychange', refresh)
    return () => {
      s.stopped = true; s.controller?.abort()
      window.clearInterval(timer); window.clearInterval(stale)
      window.removeEventListener('focus', refresh); document.removeEventListener('visibilitychange', refresh)
      if (session.current === s) session.current = null
    }
  }, [active, read])

  const tool = (id: number) => active && fresh && Number.isInteger(id) && id >= 0 && id < 12 ? state?.tools[id] ?? null : null
  const busy = sending || state?.busy === true
  const allowed = (id: number, target: number) => {
    const value = tool(id)
    return !!value && !busy && Number.isInteger(target) && target >= 0 && target <= 999
      && (target === 0 ? value.off_allowed : value.set_allowed && value.min_target !== null
        && value.max_target !== null && target >= value.min_target && target <= value.max_target)
  }
  const setTarget = async (id: number, target: number) => {
    const s = session.current
    if (!s || s.stopped || writing.current || !allowed(id, target)) return false
    writing.current = true; setSending(true); setError(null)
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 15000)
    try {
      const response = await fetch('/api/u1x8/nozzles', {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-U1X8-Action': 'nozzle-target' },
        body: JSON.stringify({ tool_id: id, target }), signal: controller.signal,
      })
      const value = await response.json()
      if (!response.ok || value.accepted !== true || typeof value.id !== 'string') {
        throw new Error(value.error || 'Nozzle target was not accepted')
      }
      const deadline = performance.now() + 115000
      while (!s.stopped && session.current === s && performance.now() < deadline) {
        const status = await read(s)
        if (status && status.job.id === value.id) {
          if (status.job.phase === 'complete') return true
          if (status.job.phase === 'failed') throw new Error(status.job.error || 'Native heater command failed')
        }
        await new Promise(resolve => window.setTimeout(resolve, 350))
      }
      throw new Error('Temperature acknowledgement unavailable; check the live target before retrying')
    } catch (cause) {
      if (!s.stopped && session.current === s) setError(cause instanceof Error && cause.name !== 'AbortError'
        ? cause.message : 'Temperature response unavailable; no request is retried automatically')
      return false
    } finally {
      window.clearTimeout(timeout); writing.current = false; setSending(false)
      if (!s.stopped && session.current === s) void read(s)
    }
  }
  return { tool, allowed, busy, error, setTarget, dismiss: () => setError(null) }
}
