import { useCallback, useEffect, useRef, useState } from 'react'

type Session = {
  stopped: boolean
  running: boolean
  on: boolean | null
  controller: AbortController | null
}

// This hook controls only the white cavity LED. All other printer controls stay local.
export function useCaseLight() {
  const [on, setOn] = useState<boolean | null>(null)
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const current = useRef<Session | null>(null)

  const request = useCallback(async (session: Session, desired?: boolean) => {
    if (session.stopped || session.running) return
    session.running = true
    setBusy(true)
    const previous = session.on
    // Immediate touch feedback; confirmed state still comes from the printer.
    if (desired !== undefined) setOn(desired)
    const controller = new AbortController()
    session.controller = controller
    const timeout = window.setTimeout(() => controller.abort(), 10000)
    try {
      const response = await fetch('/api/u1x8/case-light', {
        method: desired === undefined ? 'GET' : 'POST',
        cache: 'no-store',
        headers: desired === undefined ? undefined : {
          'Content-Type': 'application/json',
          'X-U1X8-Action': 'case-light',
        },
        body: desired === undefined ? undefined : JSON.stringify({ on: desired }),
        signal: controller.signal,
      })
      const state = await response.json()
      if (!response.ok) throw new Error(state.error || 'Case light unavailable')
      if (state.live !== true || state.object !== 'led cavity_led' || typeof state.on !== 'boolean') {
        throw new Error('Case light returned an unexpected state')
      }
      if (!session.stopped && current.current === session) {
        session.on = state.on
        setOn(state.on)
        setError(null)
      }
    } catch (cause) {
      if (!session.stopped && current.current === session) {
        session.on = null
        setOn(previous)
        setError(cause instanceof Error ? cause.message : 'Case light unavailable')
      }
    } finally {
      window.clearTimeout(timeout)
      session.running = false
      session.controller = null
      if (!session.stopped && current.current === session) setBusy(false)
    }
  }, [])

  useEffect(() => {
    const session: Session = { stopped: false, running: false, on: null, controller: null }
    current.current = session
    const refresh = () => {
      if (document.visibilityState === 'visible') void request(session)
    }
    refresh()
    const timer = window.setInterval(refresh, 5000)
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      session.stopped = true
      session.controller?.abort()
      window.clearInterval(timer)
      window.removeEventListener('focus', refresh)
      document.removeEventListener('visibilitychange', refresh)
      if (current.current === session) current.current = null
    }
  }, [request])

  const toggle = useCallback(() => {
    const session = current.current
    if (session) void request(session, session.on === null ? undefined : !session.on)
  }, [request])

  return { on, busy, error, toggle }
}
