import { useCallback, useEffect, useRef, useState } from 'react'

type QueueItem = { tool_id: number; state: string; profile: { material: string }; loaded: { material: string } | null; target: number; error: string | null; clear_mm?: number; hot_mm_done?: number; cooling_mm_done?: number }
type QueueJob = { id: string | null; phase: string; action?: 'load' | 'unload'; index: number; stage?: string; native_stage?: string; current_tool?: number; temperature?: number; target?: number; error?: string | null; items: QueueItem[] }
type QueueTool = { tool_id: number; load_state: 'loaded' | 'unloaded' | 'unknown'; load_allowed: boolean; unload_allowed: boolean; reason: string; load_reason?: string; unload_reason?: string; filament_detected: boolean | null; loaded_material: string | null }
type Snapshot = { schema: number; live: boolean; busy: boolean; cancel_requested?: boolean; error?: string | null; tools: QueueTool[]; job: QueueJob }
const activePhases = ['starting', 'running']
const token = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('')

export function useFilamentWorkflow(active: boolean) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [visible, setVisible] = useState(false)
  const [watching, setWatching] = useState(false)
  const mounted = useRef(true)
  const pending = useRef(false)
  const posting = useRef(false)
  const last = useRef(0)
  const refresh = useCallback(async () => {
    if (pending.current || !mounted.current) return
    pending.current = true
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 4000)
    try {
      const response = await fetch('/api/u1x12/filament-workflow', { cache: 'no-store', signal: controller.signal })
      const value: Snapshot = await response.json()
      if (!response.ok || value.schema !== 1 || value.live !== true || value.tools.length !== 12
          || value.tools.some((t, i) => t.tool_id !== i || typeof t.load_allowed !== 'boolean' || typeof t.unload_allowed !== 'boolean'
            || !['loaded','unloaded','unknown'].includes(t.load_state))
          || !value.job || !['idle', ...activePhases, 'failed', 'complete', 'cancelled'].includes(value.job.phase)) {
        throw Error('Manual filament status unavailable')
      }
      if (!mounted.current) return
      last.current = performance.now()
      setSnapshot(value)
      const busy = activePhases.includes(value.job.phase)
      setWatching(busy)
      if (busy || value.job.phase === 'failed') setVisible(true)
    } catch {
      if (mounted.current) setSnapshot(null)
    } finally {
      clearTimeout(timeout)
      pending.current = false
    }
  }, [])
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  useEffect(() => {
    if (!active && !watching) return
    void refresh()
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void refresh()
      if (performance.now() - last.current > 6500) setSnapshot(null)
    }, 1000)
    const focus = () => void refresh()
    window.addEventListener('focus', focus)
    return () => { clearInterval(timer); window.removeEventListener('focus', focus) }
  }, [active, watching, refresh])
  const send = useCallback(async (action: 'load' | 'unload' | 'retry' | 'skip' | 'cancel', tools: number[] = []) => {
    if (posting.current) return
    posting.current = true
    setSending(true); setError(null); setVisible(true)
    const body = action === 'load' || action === 'unload'
      ? { action, tool_ids: [...tools].sort((a, b) => a - b), request_id: token() }
      : action === 'cancel' ? { action, job_id: snapshot?.job.id }
      : { action, job_id: snapshot?.job.id, request_id: token() }
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 8000)
    try {
      const response = await fetch('/api/u1x12/filament-workflow', { method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-U1X8-Action': 'manual-filament' },
        body: JSON.stringify(body), signal: controller.signal })
      const value = await response.json()
      if (!response.ok) throw Error(value.error || 'Manual filament request was rejected')
      setWatching(true)
      await refresh()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Response unavailable; check live queue status')
      void refresh() // Read to reconcile; never submit a duplicate operation.
    } finally { clearTimeout(timeout); posting.current = false; setSending(false) }
  }, [sending, snapshot?.job.id, refresh])
  const allowed = (action: 'load' | 'unload', tools: number[]) => !sending && !!snapshot && !snapshot.busy
    && tools.length > 0 && tools.every(i => snapshot.tools[i]?.[`${action}_allowed`])
  const reason = (action: 'load' | 'unload', tools: number[]) => !tools.length ? 'Select toolheads'
    : tools.map(i => snapshot?.tools[i]).find(t => !t?.[`${action}_allowed`])?.[`${action}_reason`] ?? 'Start manual ' + action
  const state = (id: number) => snapshot?.tools[id]?.load_state ?? 'unknown'
  return { snapshot, sending, error, visible, busy: sending || !!snapshot?.busy || watching,
    allowed, reason, state, send, close: () => { if (!snapshot?.busy) { setVisible(false); setError(null) } } }
}
