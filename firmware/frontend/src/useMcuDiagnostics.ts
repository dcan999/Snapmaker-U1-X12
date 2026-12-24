import { useEffect, useState } from 'react'

export type McuState = 'connected' | 'warning' | 'missing' | 'disabled' | 'not_configured' | 'unknown' | 'fault' | 'stale'
export type McuRow = {
  id: string; object: string | null; name: string; group: string; tool_id: number | null
  state: McuState; connected: boolean | null; configured: boolean; optional: boolean
  reason: string; firmware: string | null; chip: string | null; serial: string; transport: string | null
  stats: Record<string, number | null>; recent_errors: number | null
}
export type McuSnapshot = {
  schema: 1; read_only: true; live: boolean; printer_state: string; message: string
  connected_count: number; listed_count: number; missing_count: number; rows: McuRow[]
  usb_hubs?: UsbHubRow[]
  can_devices?: CanDevices
}
const canDeviceIds = ['UCAN', 'D2RD', 'D2LD', 'D3RD', 'D3LD'] as const
export type CanDeviceId = typeof canDeviceIds[number]
type CanDevices = Partial<Record<CanDeviceId, { state: McuState; reason: string }>>
export type UsbHubRow = {
  id: string; name: string; group: string; state: McuState; connected: boolean | null
  configured: boolean; reason: string; port: string | null; device: string | null
  speed_mbps: number | null; ports: number | null; populated_ports: number | null
}
const states: McuState[] = ['connected', 'warning', 'missing', 'disabled', 'not_configured', 'unknown', 'fault', 'stale']
const POLL_MS = 2000
const REQUEST_MS = 4000
const FRESH_MS = 8000

function valid(value: McuSnapshot): boolean {
  return value?.schema === 1 && value.read_only === true && typeof value.live === 'boolean'
    && typeof value.printer_state === 'string' && typeof value.message === 'string'
    && Array.isArray(value.rows) && value.rows.length <= 128
    && new Set(value.rows.map(row => row?.id)).size === value.rows.length
    && value.listed_count === value.rows.length
    && value.connected_count === value.rows.filter(row => row?.connected === true).length
    && value.missing_count === value.rows.filter(row => row?.state === 'missing').length
    && value.rows.every(row => row && typeof row.id === 'string' && typeof row.name === 'string'
      && typeof row.group === 'string' && typeof row.reason === 'string' && states.includes(row.state)
      && (row.tool_id === null || (Number.isInteger(row.tool_id) && row.tool_id >= 0 && row.tool_id < 12))
      && (row.connected === null || typeof row.connected === 'boolean')
      && (row.connected === true) === ['connected', 'warning'].includes(row.state)
      && typeof row.configured === 'boolean' && typeof row.optional === 'boolean'
      && (row.object === null || typeof row.object === 'string')
      && (row.firmware === null || typeof row.firmware === 'string')
      && (row.chip === null || typeof row.chip === 'string')
      && typeof row.serial === 'string' && (row.transport === null || typeof row.transport === 'string')
      && row.stats && typeof row.stats === 'object'
      && Object.values(row.stats).every(n => n === null || (typeof n === 'number' && Number.isFinite(n) && n >= 0)))
    && (value.live || value.connected_count === 0)
    && (value.can_devices === undefined || (value.can_devices !== null
      && typeof value.can_devices === 'object' && !Array.isArray(value.can_devices)
      && Object.entries(value.can_devices).every(([id, row]) => canDeviceIds.some(device => id === device)
        && row && states.includes(row.state) && typeof row.reason === 'string'
        && (value.live || !['connected', 'warning'].includes(row.state)))))
    && (value.usb_hubs === undefined || (Array.isArray(value.usb_hubs) && value.usb_hubs.length === 2
      && value.usb_hubs.every((row, i) => row && row.id === `usb_hub_${i + 1}` && row.name === `HUB${i + 1}`
        && typeof row.group === 'string' && typeof row.reason === 'string' && states.includes(row.state)
        && (row.connected === null || typeof row.connected === 'boolean')
        && (row.connected === true) === ['connected', 'warning'].includes(row.state)
        && typeof row.configured === 'boolean'
        && (row.port === null || typeof row.port === 'string')
        && (row.device === null || typeof row.device === 'string')
        && [row.speed_mbps, row.ports, row.populated_ports].every(n => n === null
          || (typeof n === 'number' && Number.isFinite(n) && n >= 0)))))
}

export function useMcuDiagnostics(enabled = true) {
  const [snapshot, setSnapshot] = useState<McuSnapshot | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    if (!enabled) {
      setSnapshot(null)
      setError(null)
      return
    }
    let stopped = false
    type Pending = { controller: AbortController; deadline?: number }
    let pending: Pending | null = null
    let next: number | undefined
    let stale: number | undefined
    const clear = (reason: string) => {
      window.clearTimeout(stale)
      setError(reason)
      setSnapshot(previous => previous && ({ ...previous, live: false, connected_count: 0, missing_count: 0,
        printer_state: 'unavailable', message: reason, rows: previous.rows.map(row => ({ ...row,
          state: row.configured ? 'unknown' : 'not_configured', connected: null,
          reason: 'Live data expired; connection cannot be confirmed' })),
        can_devices: previous.can_devices && Object.fromEntries(Object.entries(previous.can_devices).map(([id, row]) => [
          id, { state: row.state === 'not_configured' ? 'not_configured' : 'unknown',
            reason: 'Live data expired; CAN status cannot be confirmed' },
        ])),
        usb_hubs: previous.usb_hubs?.map(row => ({ ...row,
          state: row.configured ? 'unknown' : 'not_configured', connected: null,
          reason: 'Live data expired; USB enumeration cannot be confirmed' })) }))
    }
    const schedule = () => {
      window.clearTimeout(next)
      if (!stopped && document.visibilityState === 'visible') next = window.setTimeout(refresh, POLL_MS)
    }
    const cancel = () => {
      const old = pending
      pending = null
      if (old) {
        window.clearTimeout(old.deadline)
        old.controller.abort()
      }
    }
    const refresh = () => {
      if (stopped || pending || document.visibilityState !== 'visible') return
      window.clearTimeout(next)
      const request: Pending = { controller: new AbortController() }
      pending = request
      const active = () => !stopped && pending === request
      // Release the polling slot ourselves. Recovery must not depend on fetch
      // or response.json settling after Chromium receives an abort signal.
      request.deadline = window.setTimeout(() => {
        if (!active()) return
        cancel()
        clear('Status request timed out')
        schedule()
      }, REQUEST_MS)
      void (async () => {
        try {
          const response = await fetch('/api/u1x8/mcus', { cache: 'no-store', signal: request.controller.signal })
          if (!response.ok) throw new Error(`Status HTTP ${response.status}`)
          const value = await response.json() as McuSnapshot
          if (!active()) return
          if (!valid(value)) throw new Error('Invalid status response')
          setSnapshot(value)
          setError(value.live ? null : value.message)
          window.clearTimeout(stale)
          stale = window.setTimeout(() => clear('Status data expired'), FRESH_MS)
        } catch (failure) {
          if (active()) clear(failure instanceof Error && /^(Status HTTP \d+|Invalid status response)$/.test(failure.message)
            ? failure.message : 'Status request failed')
        } finally {
          if (active()) {
            window.clearTimeout(request.deadline)
            pending = null
            schedule()
          }
        }
      })()
    }
    const visibility = () => {
      if (document.visibilityState === 'visible') { refresh(); return }
      cancel()
      window.clearTimeout(next)
      clear('Page paused')
    }
    refresh()
    document.addEventListener('visibilitychange', visibility)
    window.addEventListener('pageshow', refresh)
    window.addEventListener('focus', refresh)
    return () => {
      stopped = true
      cancel()
      window.clearTimeout(next)
      window.clearTimeout(stale)
      document.removeEventListener('visibilitychange', visibility)
      window.removeEventListener('pageshow', refresh)
      window.removeEventListener('focus', refresh)
    }
  }, [enabled])
  return enabled ? { snapshot, error } : { snapshot: null, error: null }
}
