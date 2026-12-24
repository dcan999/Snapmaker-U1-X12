import { useCallback, useEffect, useRef, useState } from 'react'

type Assignment = { tool_id: number; material: string; color: string; editable: boolean; source: string }
type Snapshot = { schema: number; live: boolean; tools: Assignment[] }
type Change = { material: string; color?: never } | { color: string; material?: never }
type Session = { stopped: boolean; kind: 'read' | 'write' | null; serial: number; controller: AbortController | null; writeError: boolean }

export function useFilaments() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const current = useRef<Session | null>(null)

  const request = useCallback(async (session: Session, change?: { tool_id: number; change: Change }) => {
    if (session.stopped || session.kind === 'write' || (!change && session.kind)) return false
    // A user edit takes priority over an in-flight background read.
    session.controller?.abort()
    const serial = ++session.serial
    session.kind = change ? 'write' : 'read'
    if (change) { session.writeError = false; setSaving(true); setError(null) }
    const controller = new AbortController()
    session.controller = controller
    const timeout = window.setTimeout(() => controller.abort(), 12000)
    const active = () => !session.stopped && current.current === session && serial === session.serial
    try {
      const response = await fetch('/api/u1x8/filaments', {
        method: change ? 'POST' : 'GET', cache: 'no-store', signal: controller.signal,
        headers: change ? { 'Content-Type': 'application/json', 'X-U1X8-Action': 'filament-metadata' } : undefined,
        body: change ? JSON.stringify(change) : undefined,
      })
      const value = await response.json()
      if (!response.ok) throw new Error(value.error || 'Filament settings unavailable')
      if (value.schema !== 1 || value.live !== true || !Array.isArray(value.tools) || value.tools.length !== 12
        || value.tools.some((item: Assignment, i: number) => item.tool_id !== i || typeof item.material !== 'string'
          || !/^#[0-9A-Fa-f]{6}$/.test(item.color) || typeof item.editable !== 'boolean')) {
        throw new Error('Unexpected filament assignment data')
      }
      if (!active()) return false
      setSnapshot(value)
      if (!session.writeError) setError(null)
      return true
    } catch (cause) {
      if (active()) {
        if (change) session.writeError = true
        setError(cause instanceof Error ? cause.message : 'Filament settings unavailable')
      }
      return false
    } finally {
      window.clearTimeout(timeout)
      if (active()) { session.kind = null; session.controller = null; setSaving(false) }
    }
  }, [])

  useEffect(() => {
    const session: Session = { stopped: false, kind: null, serial: 0, controller: null, writeError: false }
    current.current = session
    const refresh = () => { if (document.visibilityState === 'visible') void request(session) }
    refresh()
    const timer = window.setInterval(refresh, 5000)
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      session.stopped = true; session.controller?.abort(); window.clearInterval(timer)
      window.removeEventListener('focus', refresh); document.removeEventListener('visibilitychange', refresh)
      if (current.current === session) current.current = null
    }
  }, [request])

  const save = useCallback((tool_id: number, change: Change) => {
    const session = current.current
    return session ? request(session, { tool_id, change }) : Promise.resolve(false)
  }, [request])

  return { tools: snapshot?.tools, ready: snapshot !== null, saving, error, save }
}
