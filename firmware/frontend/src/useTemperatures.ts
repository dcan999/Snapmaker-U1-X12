import { useEffect, useState } from 'react'

type Reading = { tool_id: number; object: string; temperature: number | null }
const objects = ['extruder', ...Array.from({ length: 11 }, (_, i) => `extruder${i + 1}`)]

export function useTemperatures() {
  const [temperatures, setTemperatures] = useState<(number | null)[] | null>(null)

  useEffect(() => {
    let stopped = false
    let generation = 0
    let controller: AbortController | null = null
    let next: number | undefined
    let stale: number | undefined
    const clear = () => {
      window.clearTimeout(stale)
      setTemperatures(null)
    }
    const refresh = async () => {
      if (stopped || controller || document.visibilityState !== 'visible') return
      window.clearTimeout(next)
      const serial = ++generation
      const request = new AbortController()
      controller = request
      const timeout = window.setTimeout(() => request.abort(), 3500)
      const active = () => !stopped && serial === generation
      try {
        const response = await fetch('/api/u1x8/temperatures', { cache: 'no-store', signal: request.signal })
        const value = await response.json()
        if (!response.ok || value.schema !== 1 || value.live !== true || value.read_only !== true
          || value.unit !== 'celsius' || !Array.isArray(value.tools) || value.tools.length !== 12
          || value.tools.some((item: Reading, i: number) => !item || item.tool_id !== i || item.object !== objects[i]
            || (item.temperature !== null && (typeof item.temperature !== 'number' || !Number.isFinite(item.temperature))))) {
          throw new Error('Live tool temperatures unavailable')
        }
        if (active()) {
          setTemperatures(value.tools.map((item: Reading) => item.temperature))
          window.clearTimeout(stale)
          stale = window.setTimeout(clear, 5000)
        }
      } catch {
        if (active()) clear()
      } finally {
        window.clearTimeout(timeout)
        if (active()) {
          controller = null
          next = window.setTimeout(() => { void refresh() }, 1000)
        }
      }
    }
    const visibility = () => {
      if (document.visibilityState === 'visible') { void refresh(); return }
      ++generation
      controller?.abort()
      controller = null
      window.clearTimeout(next)
      clear()
    }
    const focus = () => { void refresh() }
    void refresh()
    document.addEventListener('visibilitychange', visibility)
    window.addEventListener('focus', focus)
    return () => {
      stopped = true
      controller?.abort()
      window.clearTimeout(next)
      window.clearTimeout(stale)
      document.removeEventListener('visibilitychange', visibility)
      window.removeEventListener('focus', focus)
    }
  }, [])

  return temperatures
}
