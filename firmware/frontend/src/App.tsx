import { useEffect, useMemo, useState } from 'react'
import { useCaseLight } from './useCaseLight'
import { useFilaments } from './useFilaments'
import { useTemperatures } from './useTemperatures'
import { useHome } from './useHome'
import { useToolChange } from './useToolChange'
import { useManualMotion } from './useManualMotion'
import { useNozzles } from './useNozzles'
import { duration, usePrintJob } from './usePrintJob'
import { McuDiagnostics } from './McuDiagnostics'
import { useMcuDiagnostics } from './useMcuDiagnostics'
import { useFilamentWorkflow } from './useFilamentWorkflow'
import { CanDockControls } from './CanDockControls'
import { StockMode } from './StockMode'
import { DockPower } from './DockPower'

type FullscreenPage = 'toolheads' | 'diagnostics' | 'dock-motion' | 'stock-mode' | 'dock-power'
type Page = 'print' | 'control' | 'files' | 'settings' | FullscreenPage
const fullscreenPages: readonly Page[] = ['toolheads', 'diagnostics', 'dock-motion', 'stock-mode', 'dock-power']
type ToolDialog = 'color' | 'filament' | 'temperature' | null

type Tool = {
  id: number
  material: string
  color: string
}

const initialTools: Tool[] = [
  { id: 1, material: 'PLA', color: '#2563eb' },
  { id: 2, material: 'PLA', color: '#f8fafc' },
  { id: 3, material: 'PETG', color: '#1d4ed8' },
  { id: 4, material: 'PLA', color: '#60a5fa' },
  { id: 5, material: 'ABS', color: '#172554' },
  { id: 6, material: 'PLA', color: '#93c5fd' },
  { id: 7, material: 'TPU', color: '#1e40af' },
  { id: 8, material: 'PLA', color: '#64748b' },
  ...Array.from({ length: 4 }, (_, i) => ({ id: i + 9, material: '—', color: '#FFFFFF' })),
]

function Icon({
  name,
  size = 18,
}: {
  name: 'print' | 'control' | 'toolheads' | 'files' | 'settings' | 'pause' | 'play' | 'stop' | 'fan' | 'bed' | 'wifi'
  size?: number
}) {
  const paths = {
    print: <><path d="M5 7V3h14v4M6 17H4a2 2 0 0 1-2-2v-5a3 3 0 0 1 3-3h14a3 3 0 0 1 3 3v5a2 2 0 0 1-2 2h-2" /><path d="M6 13h12v8H6z" /><path d="M18 10h.01" /></>,
    control: <><path d="M12 2v20M2 12h20" /><path d="m8 6 4-4 4 4M8 18l4 4 4-4M6 8l-4 4 4 4M18 8l4 4-4 4" /></>,
    toolheads: <><path d="M7 3h10v5l-2 3H9L7 8zM9 11v4l3 5 3-5v-4" /><path d="M5 3h14M10 15h4" /></>,
    files: <><path d="M3 6h7l2 2h9v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" /><path d="M3 6V5a2 2 0 0 1 2-2h5l2 3" /></>,
    settings: <><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1-2.8 2.8-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.6v.2h-4V21a1.7 1.7 0 0 0-1-1.6 1.7 1.7 0 0 0-1.9.3l-.1.1L4.2 17l.1-.1a1.7 1.7 0 0 0 .3-1.9A1.7 1.7 0 0 0 3 14H2.8v-4H3a1.7 1.7 0 0 0 1.6-1 1.7 1.7 0 0 0-.3-1.9L4.2 7 7 4.2l.1.1a1.7 1.7 0 0 0 1.9.3A1.7 1.7 0 0 0 10 3V2.8h4V3a1.7 1.7 0 0 0 1 1.6 1.7 1.7 0 0 0 1.9-.3l.1-.1L19.8 7l-.1.1a1.7 1.7 0 0 0-.3 1.9 1.7 1.7 0 0 0 1.6 1h.2v4H21a1.7 1.7 0 0 0-1.6 1Z" /></>,
    pause: <><path d="M8 5v14M16 5v14" /></>,
    play: <path d="m8 5 11 7-11 7z" />,
    stop: <rect x="6" y="6" width="12" height="12" rx="1" />,
    fan: <><circle cx="12" cy="12" r="2" /><path d="M12 10c-1-4 1-7 4-6 3 2 1 6-2 8M14 12c4-1 7 1 6 4-2 3-6 1-8-2M12 14c1 4-1 7-4 6-3-2-1-6 2-8M10 12c-4 1-7-1-6-4 2-3 6-1 8 2" /></>,
    bed: <><path d="M4 16h16M6 19h12M5 13h14l-2-7H7z" /></>,
    wifi: <><path d="M5 10a11 11 0 0 1 14 0M8 14a6 6 0 0 1 8 0M11 18a2 2 0 0 1 2 0" /></>,
  }
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {paths[name]}
    </svg>
  )
}

function App() {
  const [page, setPage] = useState<Page>('print')
  const fullscreen = fullscreenPages.includes(page)
  const [maintenanceOpen, setMaintenanceOpen] = useState(false)
  const [toolheadsReturnPage, setToolheadsReturnPage] = useState<Page>('print')
  const printJob = usePrintJob()
  const job = printJob.snapshot
  const [cancelJob, setCancelJob] = useState<{ token: string; filename: string } | null>(null)
  const [previewFailed, setPreviewFailed] = useState<string | null>(null)
  useEffect(() => {
    if (!previewFailed) return
    const timer = window.setTimeout(() => setPreviewFailed(null), 15000)
    return () => window.clearTimeout(timer)
  }, [previewFailed])
  const home = useHome(page === 'control')
  const manual = useManualMotion(page === 'control')
  const toolChange = useToolChange(page === 'toolheads' || page === 'control')
  const nozzles = useNozzles(page === 'control')
  const [previewScale, setPreviewScale] = useState(30)
  const filaments = useFilaments()
  const filamentWorkflow = useFilamentWorkflow(page === 'toolheads')
  const [filamentMode, setFilamentMode] = useState<'load' | 'unload' | null>(null)
  const [filamentFocus, setFilamentFocus] = useState(1)
  const [filamentQueue, setFilamentQueue] = useState<number[]>([])
  const temperatures = useTemperatures()
  const { snapshot: mcuSnapshot } = useMcuDiagnostics(page === 'toolheads')
  const toolMcuRows = useMemo(() => new Map(mcuSnapshot?.rows.map(row => [row.tool_id, row])), [mcuSnapshot])
  // Screen slots 1..12 map to physical firmware IDs 0..11.
  const tools = initialTools.map((tool) => {
    const assignment = filaments.tools?.[tool.id - 1]
    const current = temperatures?.[tool.id - 1]
    return { ...tool, material: assignment && assignment.material !== 'NONE' ? assignment.material : '—',
      color: assignment?.color ?? '#FFFFFF', current: current == null ? '—' : Math.round(current) }
  })
  const toolheadSlots = tools
  const [selectedTool, setSelectedTool] = useState(1)
  const focusedTool = filamentMode ? filamentFocus : selectedTool
  const toolOnline = (id: number) => mcuSnapshot?.live === true && toolMcuRows.get(id - 1)?.connected === true
  const benchTool = (id: number) => toolChange.benchArmed && id >= 5 && id <= 8
  const stockPickupLocked = (id: number) => toolChange.fixedFixture && id <= 4
  const toolSelectable = (id: number) => !stockPickupLocked(id) && (toolOnline(id) || (!filamentMode && benchTool(id)))
  const filamentScreenLocked = (id: number) => filamentMode !== null
    && filamentWorkflow.state(id) !== (filamentMode === 'load' ? 'unloaded' : 'loaded')
  const tileDisabled = (id: number) => toolChange.busy || filamentWorkflow.busy || !toolSelectable(id)
    || filamentScreenLocked(id - 1)
  const filamentStartAllowed = filamentMode !== null && !toolChange.fixedFixture && !toolChange.busy
    && filamentQueue.every(id => toolOnline(id + 1)) && filamentWorkflow.allowed(filamentMode, filamentQueue)
  const toolActionAllowed = (action: 'attach' | 'detach') => !tileDisabled(selectedTool)
    && toolChange.allowed(action, selectedTool - 1)
  const openFilamentScreen = (mode: 'load' | 'unload') => {
    if (toolChange.busy || filamentWorkflow.busy || toolChange.fixedFixture) return
    setFilamentQueue([])
    setFilamentMode(mode)
  }
  const selectTool = (id: number) => {
    if (tileDisabled(id)) return false
    if (filamentMode) setFilamentFocus(id)
    else setSelectedTool(id)
    return true
  }
  const selectQueueTool = (id: number) => {
    if (!selectTool(id) || !filamentMode || toolChange.fixedFixture) return
    setFilamentQueue(current => current.includes(id - 1) ? current.filter(i => i !== id - 1)
      : [...current, id - 1].sort((a, b) => a - b))
  }
  useEffect(() => {
    if (filamentWorkflow.busy || !filamentWorkflow.snapshot) return
    setFilamentQueue(current => {
      if (!filamentMode) return current.length ? [] : current
      const expected = filamentMode === 'load' ? 'unloaded' : 'loaded'
      const valid = current.filter(i => filamentWorkflow.snapshot!.tools[i]?.load_state === expected
        && (!mcuSnapshot?.live || toolMcuRows.get(i)?.connected === true))
      return valid.length === current.length ? current : valid
    })
  }, [filamentWorkflow.snapshot, filamentWorkflow.busy, filamentMode, mcuSnapshot, toolMcuRows])
  useEffect(() => {
    if (toolChange.fixedFixture && selectedTool <= 4) setSelectedTool(5)
  }, [toolChange.fixedFixture, selectedTool])
  const [toolDialog, setToolDialog] = useState<ToolDialog>(null)
  const [temperatureInput, setTemperatureInput] = useState('')
  const [temperatureEdited, setTemperatureEdited] = useState(false)
  const [temperatureTool, setTemperatureTool] = useState(1)
  const [temperatureToolMenu, setTemperatureToolMenu] = useState(false)
  const attachedTool = toolChange.attached
  const shownTool = toolChange.simulated ?? attachedTool
  // Extrusion follows the latched head, even while another tool is selected.
  const extrusionTool = toolChange.verified && attachedTool !== null ? tools[attachedTool - 1] : null
  const extrusionToolId = extrusionTool ? extrusionTool.id - 1 : -1
  const { on: lights, busy: lightBusy, error: lightError, toggle: toggleLights } = useCaseLight()
  const [motionDistance, setMotionDistance] = useState(10)
  const [extrusionDistance, setExtrusionDistance] = useState(10)
  const [extrusionSpeed, setExtrusionSpeed] = useState(5)
  const [stockUIStatus, setStockUIStatus] = useState<'idle' | 'opening' | 'error'>('idle')

  const openStockUI = async () => {
    if (stockUIStatus === 'opening') return
    setStockUIStatus('opening')
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 4000)
    try {
      const response = await fetch('/api/u1x8/stock', {
        method: 'POST',
        headers: { 'X-U1X8-Action': 'stock' },
        signal: controller.signal,
      })
      if (!response.ok) throw new Error('Stock UI switch was not accepted')
    } catch {
      setStockUIStatus('error')
    } finally {
      window.clearTimeout(timeout)
    }
  }

  const selected = tools[focusedTool - 1]
  const temperatureSlot = nozzles.tool(temperatureTool - 1)
  const temperatureReading = tools[temperatureTool - 1]
  const closeDialog = () => {
    if (toolDialog !== 'temperature' || !nozzles.busy) {
      setToolDialog(null)
      setTemperatureToolMenu(false)
    }
  }
  const chooseTemperatureTool = (toolId: number) => {
    const reading = nozzles.tool(toolId - 1)
    setTemperatureTool(toolId) // freeze target identity for this dialog
    setTemperatureInput(reading?.target == null ? '' : String(Math.round(reading.target)))
    setTemperatureEdited(false)
    setTemperatureToolMenu(false)
    nozzles.dismiss()
  }
  const openTemperature = () => {
    chooseTemperatureTool(extrusionTool?.id ?? temperatureTool)
    setToolDialog('temperature')
    if (!extrusionTool) setTemperatureToolMenu(true)
  }
  const setNozzleTemperature = async () => {
    if (!/^[0-9]{1,3}$/.test(temperatureInput)) return
    if (await nozzles.setTarget(temperatureTool - 1, Number(temperatureInput))) setToolDialog(null)
  }
  const swapTarget = shownTool !== null && shownTool !== selectedTool
  const metadataEditable = toolOnline(focusedTool) && !tileDisabled(focusedTool) && filaments.ready
    && filaments.tools?.[focusedTool - 1]?.editable === true
  const testProfileLabel = toolChange.benchArmed
    ? toolChange.testScale != null
      ? `${Math.round(toolChange.testScale * 100)}% · ${toolChange.testAccelMode === 'stock' ? 'stock accel' : `A${toolChange.testAccel ?? 100}`} · Y${toolChange.testClearY}`
      : `Moves ≤${toolChange.testSpeed ?? 5} mm/s`
    : 'Empty carriage · clear front'
  const updateSelectedTool = async (changes: { material: string; color?: never } | { color: string; material?: never }) => {
    if (!metadataEditable || filaments.saving) return
    if (await filaments.save(focusedTool - 1, changes)) setToolDialog(null)
  }

  return (
    <main className="device-shell">
      <div className="preview-controls">
        <div>
          <strong>Physical-size preview</strong>
          <span>Adjust until the screen measures 2.8″ × 2.1″</span>
        </div>
        <label>
          <input
            type="range"
            min="20"
            max="100"
            value={previewScale}
            onChange={(event) => setPreviewScale(Number(event.target.value))}
          />
          <output>{previewScale}%</output>
        </label>
        <button onClick={() => setPreviewScale(100)}>1:1 pixels</button>
      </div>
      <div
        className="screen-stage"
        style={{ width: 480 * previewScale / 100, height: 320 * previewScale / 100 }}
      >
        <section
          className={fullscreen ? `screen ${page}-fullscreen` : 'screen'}
          style={{ transform: `scale(${previewScale / 100})` }}
          aria-label="Snapmaker U1-X12 printer controls"
        >
        {!fullscreen && <header className="topbar">
          <div className="brand">
            <span>U1-X12</span>
          </div>
          <div className="print-status">
            <span className="status-dot" style={{ background: job?.connected ? job.state === 'error' ? '#ef4444' : '#60a5fa' : '#64748b' }} />
            <span>{printJob.label}</span>
          </div>
          <div className="status">
            <button
              className="case-light-toggle"
              aria-label={lightError ? 'Case light unavailable; tap to retry' : 'Toggle case light'}
              aria-pressed={lights ?? undefined}
              aria-busy={lightBusy}
              disabled={lightBusy}
              title={lightError ?? 'Toggle case light'}
              onClick={toggleLights}
            >
              <span>{lightError ? 'LIGHT !' : 'LIGHT'}</span>
              <i className={lights ? 'on' : ''} />
            </button>
            <span title={job?.connected ? 'Printer connected' : 'Printer status unavailable'} style={{ opacity: job?.connected ? 1 : 0.35 }}><Icon name="wifi" size={16} /></span>
            <time>{printJob.clock}</time>
          </div>
        </header>}

        <div className="workspace">
          {page === 'print' && (
            <div className="dashboard">
              <section className="print-card">
                <div className="print-preview">
                  {job?.thumbnail && previewFailed !== job.thumbnail ? (
                    <img className="job-thumbnail" src={job.thumbnail} alt="Current print preview" onError={() => setPreviewFailed(job.thumbnail)} />
                  ) : (
                    <div className="job-preview-empty"><Icon name="print" size={38} /><span>{!job?.live ? 'Preview unavailable' : job.filename ? 'No preview available' : 'No active print'}</span></div>
                  )}
                  <span className="layer-label">{job?.filename ? `LAYER ${job.current_layer ?? '—'} / ${job.total_layer ?? '—'}` : '—'}</span>
                </div>
                <div className="print-info">
                  <div className="file-row">
                    <div>
                      <span className="eyebrow">{job?.filename ? 'CURRENT PRINT' : 'PRINT STATUS'}</span>
                      <strong title={job?.filename || printJob.label}>{job?.filename || (job?.live ? 'No active print' : 'Status unavailable')}</strong>
                    </div>
                    <b>{job?.progress == null ? '—' : `${Math.floor(job.progress * 100)}%`}</b>
                  </div>
                  <div className="progress-track" role="progressbar" aria-label="Print progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={job?.progress == null ? undefined : Math.floor(job.progress * 100)}><span style={{ width: `${(job?.progress ?? 0) * 100}%` }} /></div>
                  <div className="metrics">
                    <div><span>Elapsed</span><strong>{duration(job?.elapsed)}</strong></div>
                    <div title="Estimate from the slicer's total time minus native active printing time"><span>Remaining</span><strong>{job?.remaining == null ? '—' : `${job.remaining > 0 ? '~' : ''}${duration(job.remaining)}`}</strong></div>
                    <div><span>Speed</span><strong>{job?.speed_percent == null ? '—' : `${Math.round(job.speed_percent)}%`}</strong></div>
                  </div>
                  {job?.message && <p className="job-message" role="status" title={job.message}>{job.message}</p>}
                  <div className="print-actions">
                    <button className="action-primary" disabled={!printJob.allowed(job?.state === 'paused' ? 'resume' : 'pause')} onClick={() => void printJob.start(job?.state === 'paused' ? 'resume' : 'pause', job?.job_token ?? null)} aria-busy={printJob.busy}>
                      <Icon name={job?.state === 'paused' ? 'play' : 'pause'} size={16} />
                      {printJob.busy ? 'Wait' : job?.state === 'paused' ? 'Resume' : 'Pause'}
                    </button>
                    <button className="action-secondary" disabled={!printJob.allowed('cancel')} onClick={() => { if (job?.job_token) setCancelJob({ token: job.job_token, filename: job.filename }) }}><Icon name="stop" size={17} /> Cancel</button>
                  </div>
                </div>
              </section>

            </div>
          )}

          {page === 'print' && printJob.error && !cancelJob && (
            <div className="tool-modal">
              <section className="tool-dialog" role="alertdialog" aria-modal="true" aria-labelledby="print-error-title">
                <div className="dialog-heading"><div><span className="eyebrow">PRINT</span><h3 id="print-error-title">Print action unavailable</h3></div><button onClick={printJob.dismiss} aria-label="Close print error">×</button></div>
                <p style={{ marginTop: 20, lineHeight: 1.5 }}>{printJob.error}</p>
              </section>
            </div>
          )}

          {page === 'print' && cancelJob && (
            <div className="tool-modal">
              <section className="tool-dialog" role="alertdialog" aria-modal="true" aria-labelledby="cancel-print-title">
                <div className="dialog-heading"><div><span className="eyebrow">PRINT</span><h3 id="cancel-print-title">Cancel this print?</h3></div><button onClick={() => setCancelJob(null)} aria-label="Close cancellation">×</button></div>
                <p className="cancel-filename">{cancelJob.filename}</p>
                <p>{cancelJob.token === job?.job_token ? 'The printer will use its normal cancellation routine.' : 'The print has changed. Close this dialog and review the current job.'}</p>
                <div className="cancel-actions"><button onClick={() => setCancelJob(null)}>Back</button><button disabled={cancelJob.token !== job?.job_token || !printJob.allowed('cancel')} onClick={() => { void printJob.start('cancel', cancelJob.token); setCancelJob(null) }}>Cancel print</button></div>
              </section>
            </div>
          )}

          {page === 'control' && home.error && (
            <div className="tool-modal">
              <section className="tool-dialog" role="alertdialog" aria-modal="true" aria-labelledby="home-error-title">
                <div className="dialog-heading">
                  <div><span className="eyebrow">MOTION</span><h3 id="home-error-title">Home unavailable</h3></div>
                  <button onClick={home.dismiss} aria-label="Close Home error">×</button>
                </div>
                <p style={{ padding: '0 16px 16px', lineHeight: 1.5 }}>{home.error}</p>
              </section>
            </div>
          )}

          {page === 'control' && (
            <div className="control-page">
              <section className="jog-card">
                <div className="section-heading">
                  <div><span className="eyebrow" role="status" title={home.reason}>{home.label}</span><strong>Manual control</strong></div>
                  <span className="all-ready" aria-label="Carriage position">
                    X {Number.isFinite(manual.position?.[0]) ? manual.position?.[0].toFixed(2) : '—'}{' '}
                    Y {Number.isFinite(manual.position?.[1]) ? manual.position?.[1].toFixed(2) : '—'}
                  </span>
                </div>
                <div className="motion-presets">
                  {[0.1, 1, 10, 100].map((distance) => (
                    <button
                      key={distance}
                      className={motionDistance === distance ? 'active' : ''}
                      onClick={() => setMotionDistance(distance)}
                    >
                      {distance}mm
                    </button>
                  ))}
                </div>
                <div className="jog-pad">
                  <button className="up" onClick={() => void manual.jog('Y+', motionDistance)} disabled={home.busy || manual.jogDisabled('Y+', motionDistance)} title={manual.jogReason}>Y+</button><button className="left" onClick={() => void manual.jog('X-', motionDistance)} disabled={home.busy || manual.jogDisabled('X-', motionDistance)} title={manual.jogReason}>X−</button><button className="home" onClick={() => void home.start()} disabled={home.disabled || manual.busy || toolChange.fixedFixture} aria-label="Home all axes" aria-busy={home.busy} title={toolChange.fixedFixture ? "Use Home XY & Arm on Toolheads" : home.reason} style={{ opacity: home.disabled || manual.busy || toolChange.fixedFixture ? 0.45 : 1 }}>{home.busy ? "WAIT" : "HOME"}</button><button className="right" onClick={() => void manual.jog('X+', motionDistance)} disabled={home.busy || manual.jogDisabled('X+', motionDistance)} title={manual.jogReason}>X+</button><button className="down" onClick={() => void manual.jog('Y-', motionDistance)} disabled={home.busy || manual.jogDisabled('Y-', motionDistance)} title={manual.jogReason}>Y−</button>
                </div>
              </section>
              <section className="extrusion-card">
                <div className="section-heading">
                  <div><span className="eyebrow" role="status" title={toolChange.verified ? manual.extrudeReason : toolChange.reason}>{!toolChange.verified ? 'UNAVAILABLE' : !extrusionTool ? 'NO TOOL' : manual.extrusionLabel(extrusionToolId)}</span><strong>Extrusion control</strong></div>
                  <span className="all-ready">{extrusionTool ? `T${extrusionTool.id}` : '—'}</span>
                </div>
                <button className="extrusion-tool" onClick={openTemperature} disabled={toolChange.busy || nozzles.busy} aria-label={extrusionTool ? `Set nozzle temperature for toolhead ${extrusionTool.id}` : 'Choose nozzle to heat'}>
                  <span style={{ background: extrusionTool?.color ?? '#475569' }} />
                  <strong>{extrusionTool ? `T${extrusionTool.id}` : '—'}</strong>
                  <small>{extrusionTool ? `${extrusionTool.material} · ${extrusionTool.current}°` : toolChange.verified ? 'No tool · Tap to heat' : 'Checking attachment'}</small>
                </button>
                <div className="extrusion-setting">
                  <label>Distance</label>
                  <div>
                    {[1, 10, 50].map((distance) => (
                      <button
                        key={distance}
                        className={extrusionDistance === distance ? 'active' : ''}
                        onClick={() => setExtrusionDistance(distance)}
                      >
                        {distance}mm
                      </button>
                    ))}
                  </div>
                </div>
                <div className="extrusion-setting">
                  <label>Speed</label>
                  <div>
                    {[1, 5, 10].map((rate) => (
                      <button
                        key={rate}
                        className={extrusionSpeed === rate ? 'active' : ''}
                        onClick={() => setExtrusionSpeed(rate)}
                      >
                        {rate}mm/s
                      </button>
                    ))}
                  </div>
                </div>
                <div className="extrusion-actions">
                  <button onClick={() => void manual.extrude('retract', extrusionToolId, extrusionDistance, extrusionSpeed)} disabled={home.busy || toolChange.busy || !extrusionTool || manual.extrudeDisabled(extrusionToolId)} title={manual.extrudeReason} aria-busy={manual.busy}>Retract</button>
                  <button onClick={() => void manual.extrude('extrude', extrusionToolId, extrusionDistance, extrusionSpeed)} disabled={home.busy || toolChange.busy || !extrusionTool || manual.extrudeDisabled(extrusionToolId)} title={manual.extrudeReason} aria-busy={manual.busy}>Extrude</button>
                </div>
              </section>
            </div>
          )}

          {page === 'control' && manual.error && (
            <div className="tool-modal">
              <section className="tool-dialog" role="alertdialog" aria-modal="true" aria-labelledby="manual-error-title">
                <div className="dialog-heading">
                  <div><span className="eyebrow">MOTION</span><h3 id="manual-error-title">Movement unavailable</h3></div>
                  <button onClick={manual.dismiss} aria-label="Close movement error">×</button>
                </div>
                <p style={{ padding: '0 16px 16px', lineHeight: 1.5 }}>{manual.error}</p>
              </section>
            </div>
          )}

          {page === 'toolheads' && toolChange.error && (
            <div className="tool-modal">
              <section className="tool-dialog" role="alertdialog" aria-modal="true" aria-labelledby="tool-change-error-title">
                <div className="dialog-heading">
                  <div><span className="eyebrow">TOOLHEADS</span><h3 id="tool-change-error-title">{toolChange.stopConfirmed ? 'Motion stopped' : 'Tool change unavailable'}</h3></div>
                  <button onClick={toolChange.dismiss} aria-label="Close tool change error">×</button>
                </div>
                <p style={{ padding: '0 16px 16px', lineHeight: 1.5 }}>{toolChange.error}</p>
                {toolChange.fixedFixture && !toolChange.stopConfirmed && <div className="bench-controls" style={{ padding: '0 16px 12px' }}>
                  <span>Stop any running test</span>
                  <button className="bench-stop" aria-label="Stop test immediately" disabled={toolChange.stopping} onClick={() => void toolChange.stop()}>STOP</button>
                </div>}
              </section>
            </div>
          )}

          {page === 'toolheads' && (
            <div className={`toolheads-page${toolChange.fixedFixture ? ' fixed-dock-test' : ''}`}>
              <div className="toolheads-title">
                <button className="toolheads-back" aria-label={filamentMode ? 'Back to Toolheads' : 'Back to main controls'} disabled={toolChange.busy || filamentWorkflow.busy}
                  onClick={() => { if (filamentMode) { setFilamentMode(null); setFilamentQueue([]) } else setPage(toolheadsReturnPage) }}>←</button>
                <h2 className="toolheads-brand" aria-label={filamentMode ? `${filamentMode === 'load' ? 'Load' : 'Unload'} filament` : 'U1-X12 toolheads'}>
                  {filamentMode ? `${filamentMode === 'load' ? 'Load' : 'Unload'} filament` : 'U1-X12'}
                </h2>
                <div className="toolhead-actions">
                  {filamentMode ? <div className="tool-action-group">
                    <button className={`${filamentMode}-button filament-start`} disabled={!filamentStartAllowed}
                      title={filamentWorkflow.reason(filamentMode, filamentQueue)}
                      onClick={() => { if (filamentStartAllowed) void filamentWorkflow.send(filamentMode, filamentQueue) }}>
                      {filamentMode === 'load' ? 'Load' : 'Unload'} selected{filamentQueue.length ? ` (${filamentQueue.length})` : ''}
                    </button>
                  </div> : !toolChange.fixedFixture && <div className="tool-action-group">
                    <button className="load-button" disabled={toolChange.busy || filamentWorkflow.busy}
                      title="Select toolheads to load" onClick={() => openFilamentScreen('load')}>Load</button>
                    <button className="unload-button" disabled={toolChange.busy || filamentWorkflow.busy}
                      title="Select toolheads to unload" onClick={() => openFilamentScreen('unload')}>Unload</button>
                  </div>}
                  {!filamentMode && <div className="tool-action-group">
                    <button
                      className="attach-button"
                      disabled={!toolActionAllowed('attach')}
                      onClick={() => void toolChange.start('attach', selectedTool - 1)}
                      aria-label={swapTarget ? 'Swap to selected toolhead' : 'Attach selected toolhead'}
                      aria-busy={toolChange.busy && toolChange.pendingAction === 'attach'}
                      title={selectedTool >= 9 ? 'Dock 3 pickup is not qualified' : selectedTool > 4 && !toolChange.benchArmed ? 'Arm the bench before an auxiliary pickup' : toolChange.reason}
                    >
                      {toolChange.busy && toolChange.pendingAction === 'attach' ? 'Wait' : swapTarget ? 'Swap' : 'Attach'}
                    </button>
                    <button
                      className="detach-button"
                      disabled={!toolActionAllowed('detach')}
                      onClick={() => void toolChange.start('detach', selectedTool - 1)}
                      aria-label="Detach selected toolhead"
                      aria-busy={toolChange.busy && toolChange.pendingAction === 'detach'}
                      title={selectedTool >= 9 ? 'Dock 3 pickup is not qualified' : selectedTool > 4 && !toolChange.benchArmed ? 'Arm the bench before auxiliary parking' : toolChange.reason}
                    >
                      {toolChange.busy && toolChange.pendingAction === 'detach' ? 'Wait' : 'Detach'}
                    </button>
                  </div>}
                </div>
                {toolChange.fixedFixture && <div className="bench-controls">
                  {toolChange.benchArmed
                    ? <button className="bench-arm" disabled={!toolChange.disarmAllowed} onClick={() => void toolChange.start('disarm', -1)}>Disarm</button>
                    : <button className="bench-arm" disabled={!toolChange.prepareAllowed} onClick={() => void toolChange.start('prepare', -1)}>Home XY &amp; Arm</button>}
                  <button className="bench-stop" disabled={toolChange.stopping} onClick={() => void toolChange.stop()}>STOP</button>
                </div>}
              </div>
              <div className="toolhead-docks">
                {[toolheadSlots.slice(0, 4), toolheadSlots.slice(4, 8), toolheadSlots.slice(8, 12)].map((dockTools, dockIndex) => (
                  <section className="dock-group" key={dockIndex}>
                    <div className="dock-heading">
                      <h3>Dock {dockIndex + 1}</h3>
                      <span className={toolChange.fixedFixture && dockIndex === 1 ? 'dock-profile' : undefined}>
                        {dockIndex === 2 ? 'T9–T12 · Pickup locked'
                          : toolChange.fixedFixture && dockIndex === 0 ? 'Stock pickup locked'
                          : toolChange.fixedFixture ? testProfileLabel : `T${dockTools[0].id}–T${dockTools[3].id}`}
                      </span>
                    </div>
                    <div className="toolhead-manager-grid">
                      {dockTools.map(tool => {
                        const row = toolMcuRows.get(tool.id - 1)
                        const online = toolOnline(tool.id)
                        const disabled = tileDisabled(tool.id)
                        const queuePosition = filamentMode ? filamentQueue.indexOf(tool.id - 1) + 1 : 0
                        const chosen = filamentMode ? queuePosition > 0 : tool.id === selectedTool && toolSelectable(tool.id)
                        const status = benchTool(tool.id) && !filamentMode ? 'Bench test'
                          : row?.connected === false || row?.state === 'not_configured' ? 'Offline' : 'No data'
                        const reason = online && stockPickupLocked(tool.id) ? 'Online. Stock pickup locked in fixed-down mode.'
                          : row?.reason ?? 'Waiting for toolhead connection status'
                        return <div
                            key={tool.id}
                            className={`manager-tool${!online ? ' offline' : ''}${tool.id === shownTool && (online || benchTool(tool.id)) ? ' attached' : ''}${chosen ? ' selected' : ''}${queuePosition ? ' filament-queued' : ''}${filamentScreenLocked(tool.id - 1) ? ' filament-opposite' : ''}`}
                            role="button" title={reason}
                            aria-disabled={disabled} aria-pressed={chosen} tabIndex={disabled ? -1 : 0}
                            onClick={() => selectQueueTool(tool.id)}
                            onKeyDown={(event) => {
                              if (event.target === event.currentTarget && (event.key === 'Enter' || event.key === ' ')) {
                                event.preventDefault()
                                selectQueueTool(tool.id)
                              }
                            }}
                          >
                            <button
                              className="manager-color" disabled={disabled || !online}
                              style={{ background: online ? tool.color : '#334155' }}
                              aria-label={`Set color for toolhead ${tool.id}`}
                              onClick={(event) => {
                                event.stopPropagation()
                                if (selectTool(tool.id)) setToolDialog('color')
                              }}
                            />
                            {queuePosition > 0 && <span className="manager-queue-index" aria-label={`Filament queue position ${queuePosition}`}>{queuePosition}</span>}
                            <span className="manager-id">T{tool.id}</span>
                            <button
                              className={`manager-material${tool.material.length > 3 ? ' manager-material-vertical' : ''}`}
                              aria-label={tool.material} disabled={disabled || !online}
                              onClick={(event) => {
                                event.stopPropagation()
                                if (selectTool(tool.id)) setToolDialog('filament')
                              }}
                            >
                              {tool.material.length > 3
                                ? tool.material.replace(/-/g, '').split('').map((letter, index) => <span key={index}>{letter}</span>)
                                : tool.material}
                            </button>
                            {online ? <strong>{tool.current}°</strong> : <strong className="manager-status">{status}</strong>}
                          </div>
                      })}
                    </div>
                  </section>
                ))}
              </div>
            </div>
          )}

          {page === 'files' && (
            <div className="files-page">
              <div className="page-title"><div><span className="eyebrow">LOCAL STORAGE</span><h2>Print files</h2></div><button>Sort: Recent</button></div>
              {[
                ['U1-X12_color_vase.gcode', '4h 58m · 42.6 MB', '8 colors'],
                ['toolhead_alignment_test.gcode', '18m · 3.1 MB', 'Calibration'],
                ['geometric_planter.gcode', '2h 24m · 18.8 MB', '4 colors'],
              ].map((file, index) => (
                <button className="file-item" key={file[0]}>
                  <span className="file-icon">{index + 1}</span>
                  <span><strong>{file[0]}</strong><small>{file[1]}</small></span>
                  <em>{file[2]}</em>
                </button>
              ))}
            </div>
          )}

          {page === 'settings' && (
            <div className="settings-page">
              <div className="setting-grid">
                <button onClick={openStockUI} disabled={stockUIStatus === 'opening'} aria-busy={stockUIStatus === 'opening'}><span>Stock UI<small>{stockUIStatus === 'opening' ? 'Opening stock UI…' : stockUIStatus === 'error' ? 'Unavailable — tap to retry' : 'Original interface'}</small></span></button>
                <button><span>Network<small>Workshop_5G</small></span></button>
                <button><span>Calibration<small>Last run 2 days ago</small></span></button>
                <button><span>AI Monitoring<small>Print failure detection</small></span></button>
                <button><span>Print Preferences<small>Defaults and behavior</small></span></button>
                <button onClick={() => setMaintenanceOpen(true)}><span>Maintenance<small>Service and diagnostics</small></span></button>
              </div>
            </div>
          )}
          {page === 'diagnostics' && <McuDiagnostics onBack={() => { setPage('settings'); setMaintenanceOpen(true) }} />}
          {page === 'dock-motion' && <CanDockControls onBack={() => { setPage('settings'); setMaintenanceOpen(true) }} />}
          {page === 'stock-mode' && <StockMode onBack={() => { setPage('settings'); setMaintenanceOpen(true) }} />}
          {page === 'dock-power' && <DockPower onBack={() => { setPage('settings'); setMaintenanceOpen(true) }} />}
        </div>

        {!fullscreen && <nav className="bottom-nav" aria-label="Main navigation">
          {([
            ['print', 'Print'],
            ['toolheads', 'Toolheads'],
            ['control', 'Control'],
            ['settings', 'Settings'],
          ] as const).map(([id, label]) => (
            <button key={id} className={page === id ? 'active' : ''} onClick={() => {
              if (id === 'toolheads') setToolheadsReturnPage(page)
              setPage(id)
            }}>
              <Icon name={id} size={17} /><span>{label}</span>
            </button>
          ))}
        </nav>}

        {maintenanceOpen && <div className="mcu-detail-backdrop"><section className="maintenance-dialog" role="dialog" aria-modal="true" aria-label="Maintenance">
          <header><div><small>SETTINGS</small><h2>Maintenance</h2></div><button onClick={() => setMaintenanceOpen(false)} aria-label="Close Maintenance">×</button></header>
          <button className="maintenance-diagnostics" onClick={() => { setMaintenanceOpen(false); setPage('diagnostics') }}>
            <span className="maintenance-check" aria-hidden="true">✓</span><span><strong>Hardware Diagnostics</strong><small>MCU connections and USB hub enumeration</small></span><b aria-hidden="true">›</b>
          </button>
          <button className="maintenance-diagnostics" onClick={() => { setMaintenanceOpen(false); setPage('dock-motion') }}>
            <span className="maintenance-check" aria-hidden="true">↕</span><span><strong>Dock Controls</strong><small>Dock 2, Dock 3 and leveling</small></span><b aria-hidden="true">›</b>
          </button>
          <button className="maintenance-diagnostics" onClick={() => { setMaintenanceOpen(false); setPage('stock-mode') }}>
            <span className="maintenance-check" aria-hidden="true">⇄</span><span><strong>Stock Mode</strong><small>Stock printing and AUX testing</small></span><b aria-hidden="true">›</b>
          </button>
          <button className="maintenance-diagnostics" onClick={() => { setMaintenanceOpen(false); setPage('dock-power') }}>
            <span className="maintenance-check" aria-hidden="true">ϟ</span><span><strong>Dock Power</strong><small>Dock current, bus voltage and energy</small></span><b aria-hidden="true">›</b>
          </button>
        </section></div>}
        {toolDialog && (
          <div className="tool-modal" role="dialog" aria-modal="true" aria-label={`Configure toolhead ${toolDialog === 'temperature' ? temperatureTool : focusedTool}`}>
            <div className="tool-dialog choice-dialog">
              <div className="dialog-heading">
                <div>
                  <span className="eyebrow" role="status" title={toolDialog === 'temperature' ? undefined : filaments.error ?? undefined}>
                    {toolDialog === 'temperature' ? `TOOLHEAD ${temperatureTool}` : filaments.saving ? 'SAVING…' : filaments.error ? 'SAVE FAILED — TAP A CHOICE TO RETRY' :
                      !toolOnline(focusedTool) ? 'TOOLHEAD CONNECTION UNAVAILABLE'
                        : filaments.tools?.[focusedTool - 1]?.editable === false ? 'READ ONLY — RFID OR PRINTER BUSY' : `TOOLHEAD ${focusedTool}`}
                  </span>
                  <h3>
                    {toolDialog === 'color' && 'Set Color'}
                    {toolDialog === 'filament' && 'Set Filament'}
                    {toolDialog === 'temperature' && (temperatureToolMenu ? 'Select Toolhead' : 'Set Nozzle Temperature')}
                  </h3>
                </div>
                <button onClick={closeDialog} disabled={toolDialog === 'temperature' ? nozzles.busy : filaments.saving} aria-label="Close">×</button>
              </div>

              {toolDialog === 'color' && (
                <div className="color-grid">
                  {[
                    ['White', '#f8fafc'], ['Gray', '#64748b'], ['Black', '#111827'],
                    ['Blue', '#2563eb'], ['Light Blue', '#60a5fa'], ['Navy', '#172554'],
                    ['Red', '#dc2626'], ['Orange', '#f97316'], ['Yellow', '#eab308'],
                    ['Green', '#16a34a'], ['Purple', '#9333ea'], ['Pink', '#db2777'],
                    ['Cyan', '#06b6d4'], ['Teal', '#0d9488'], ['Lime', '#84cc16'],
                    ['Brown', '#92400e'], ['Beige', '#d6c7a1'], ['Silver', '#cbd5e1'],
                  ].map(([name, color]) => (
                    <button key={name} disabled={filaments.saving || !metadataEditable}
                      onClick={() => void updateSelectedTool({ color })}>
                      <span style={{ background: color }} />
                      <small>{name}</small>
                    </button>
                  ))}
                </div>
              )}

              {toolDialog === 'filament' && (
                <div className="filament-grid">
                  {['PLA', 'PETG', 'ABS', 'TPU', 'ASA', 'PA-CF', 'PVA', 'PC'].map((material) => (
                    <button
                      key={material}
                      disabled={filaments.saving || !metadataEditable}
                      className={selected.material === material ? 'selected' : ''}
                      onClick={() => void updateSelectedTool({ material })}
                    >
                      <strong>{material}</strong>
                      <small>{material === 'TPU' ? 'Flexible' : material.includes('CF') ? 'Composite' : 'Standard'}</small>
                    </button>
                  ))}
                </div>
              )}
              {toolDialog === 'temperature' && (
                <div className="temperature-dialog">
                  {temperatureToolMenu ? (
                    <div className="temperature-tool-select" role="group" aria-label="Choose heating toolhead">
                      {tools.map((tool) => (
                        <button
                          key={tool.id}
                          className={tool.id === temperatureTool ? 'active' : ''}
                          aria-pressed={tool.id === temperatureTool}
                          disabled={nozzles.busy}
                          onClick={() => chooseTemperatureTool(tool.id)}
                        >
                          T{tool.id}
                        </button>
                      ))}
                    </div>
                  ) : (
                    <>
                  <div className={`temperature-readout-area${nozzles.error ? ' has-error' : ''}`}>
                    <button
                      className="temperature-readout"
                      disabled={nozzles.busy}
                      aria-label="Select heating toolhead"
                      onClick={() => setTemperatureToolMenu(true)}
                    >
                      <small>TOOLHEAD</small>
                      <strong>T{temperatureTool}</strong>
                      <b>{temperatureInput || '—'}°C</b>
                      <span>Current {temperatureReading.current}°C</span>
                    </button>
                    <span className="temperature-limit" role="status">{temperatureTool >= 9 && temperatureSlot && !temperatureSlot.set_allowed
                      ? temperatureSlot.reason : temperatureSlot?.max_target != null ? `0 = Off · Max ${temperatureSlot.max_target}°C` : 'Waiting for heater status'}</span>
                    {nozzles.error && <small className="temperature-error" role="alert">{nozzles.error}</small>}
                  </div>
                  <div className="temperature-keypad">
                    {['1', '2', '3', 'DEL', '4', '5', '6', 'CLR', '7', '8', '9', '0'].map((key) => (
                      <button
                        key={key}
                        className={key === 'DEL' || key === 'CLR' ? 'key-function' : ''}
                        disabled={nozzles.busy}
                        onClick={() => {
                          if (key === 'DEL') setTemperatureInput((value) => value.slice(0, -1))
                          else if (key === 'CLR') setTemperatureInput('')
                          else setTemperatureInput((value) => !temperatureEdited ? key : value.length < 3 ? value + key : value)
                          setTemperatureEdited(true)
                        }}
                      >
                        {key}
                      </button>
                    ))}
                  </div>
                  <div className="temperature-actions">
                    <button onClick={closeDialog} disabled={nozzles.busy}>Cancel</button>
                    <button
                      disabled={!/^[0-9]{1,3}$/.test(temperatureInput) || !nozzles.allowed(temperatureTool - 1, Number(temperatureInput))}
                      onClick={() => void setNozzleTemperature()}
                      aria-busy={nozzles.busy}
                    >
                      {nozzles.busy ? 'Wait' : 'Set'}
                    </button>
                  </div>
                    </>
                  )}
                </div>
              )}
            </div>
          </div>
        )}
        {filamentWorkflow.visible && <div className="tool-modal filament-operation" role="dialog" aria-modal="true" aria-label="Manual filament queue">
          <div className="filament-operation-heading">
            <span className="eyebrow">MANUAL FILAMENT</span>
            <h2>{filamentWorkflow.snapshot?.job.phase === 'complete' ? 'Queue complete'
              : filamentWorkflow.snapshot?.job.phase === 'cancelled' ? 'Queue cancelled'
              : filamentWorkflow.snapshot?.job.action === 'unload' ? 'Unloading' : 'Loading'}</h2>
          </div>
          <div className="filament-operation-queue" aria-label="Selected toolheads">
            {filamentWorkflow.snapshot?.job.items.map((item, index) => <span key={item.tool_id}
              className={`${item.state}${index === filamentWorkflow.snapshot!.job.index ? ' current' : ''}`}>
              T{item.tool_id + 1}{item.state === 'complete' ? ' ✓' : item.state === 'skipped' ? ' —' : ''}
            </span>)}
          </div>
          <div className="filament-operation-progress" role="status" aria-live="polite">
            {filamentWorkflow.snapshot?.job.current_tool != null && <strong>T{filamentWorkflow.snapshot.job.current_tool + 1}</strong>}
            <span>{filamentWorkflow.snapshot?.busy && filamentWorkflow.snapshot?.cancel_requested ? 'Stopping after the current stage…'
              : filamentWorkflow.snapshot?.job.phase === 'failed' ? 'Queue stopped — check this toolhead'
              : filamentWorkflow.snapshot?.job.phase === 'complete' ? 'All selected toolheads processed'
              : filamentWorkflow.snapshot?.job.phase === 'cancelled' ? 'Remaining toolheads were not processed'
              : filamentWorkflow.snapshot?.job.stage === 'hot_purge' ? 'Clearing previous material'
              : filamentWorkflow.snapshot?.job.stage === 'cooling_purge' ? 'Purging while nozzle cools'
              : filamentWorkflow.snapshot?.job.native_stage?.includes('heating') ? 'Heating nozzle'
              : filamentWorkflow.snapshot?.job.native_stage?.includes('picking') ? 'Picking up toolhead'
              : filamentWorkflow.snapshot?.job.native_stage?.includes('homing') ? 'Homing'
              : filamentWorkflow.snapshot?.job.stage === 'extrude' ? 'Loading filament'
              : filamentWorkflow.snapshot?.job.stage === 'flush' ? 'Purging nozzle'
              : filamentWorkflow.snapshot?.job.stage === 'unload' ? 'Retracting filament'
              : filamentWorkflow.snapshot ? 'Preparing toolhead' : 'Reading live queue status…'}</span>
            {filamentWorkflow.snapshot?.job.temperature != null && <b>{Math.round(filamentWorkflow.snapshot.job.temperature)}° / {filamentWorkflow.snapshot.job.target}°</b>}
            {filamentWorkflow.snapshot?.job.items[filamentWorkflow.snapshot.job.index] && <small>
              {filamentWorkflow.snapshot.job.action === 'unload' ? 'Unloading ' : 'Loading '}
              {filamentWorkflow.snapshot.job.action === 'unload'
                ? filamentWorkflow.snapshot.job.items[filamentWorkflow.snapshot.job.index].loaded?.material ?? filamentWorkflow.snapshot.job.items[filamentWorkflow.snapshot.job.index].profile.material
                : filamentWorkflow.snapshot.job.items[filamentWorkflow.snapshot.job.index].profile.material}
              {filamentWorkflow.snapshot.job.action === 'load' && filamentWorkflow.snapshot.job.items[filamentWorkflow.snapshot.job.index].loaded?.material
                && filamentWorkflow.snapshot.job.items[filamentWorkflow.snapshot.job.index].loaded?.material !== filamentWorkflow.snapshot.job.items[filamentWorkflow.snapshot.job.index].profile.material
                ? ` · clearing ${filamentWorkflow.snapshot.job.items[filamentWorkflow.snapshot.job.index].loaded?.material}` : ''}
            </small>}
            {filamentWorkflow.snapshot?.busy && filamentWorkflow.snapshot?.job.stage === 'hot_purge' && <small>
              {Math.round(filamentWorkflow.snapshot.job.items[filamentWorkflow.snapshot.job.index]?.hot_mm_done ?? 0)} / {filamentWorkflow.snapshot.job.items[filamentWorkflow.snapshot.job.index]?.clear_mm} mm filament advance
            </small>}
          </div>
          {(filamentWorkflow.error || filamentWorkflow.snapshot?.job.error) && <p className="filament-operation-error" role="alert">{filamentWorkflow.error || filamentWorkflow.snapshot?.job.error}</p>}
          <div className="filament-operation-actions">
            {filamentWorkflow.snapshot?.job.phase === 'failed' && <>
              <button disabled={filamentWorkflow.sending} onClick={() => void filamentWorkflow.send('retry')}>Retry head</button>
              <button disabled={filamentWorkflow.sending} onClick={() => void filamentWorkflow.send('skip')}>Skip head</button>
            </>}
            {filamentWorkflow.snapshot?.busy || filamentWorkflow.snapshot?.job.phase === 'failed'
              ? <button className="filament-cancel" disabled={filamentWorkflow.sending || filamentWorkflow.snapshot?.cancel_requested}
                onClick={() => void filamentWorkflow.send('cancel')}>Cancel queue</button>
              : <button disabled={filamentWorkflow.busy} onClick={filamentWorkflow.close}>Done</button>}
          </div>
        </div>}
        </section>
      </div>
    </main>
  )
}

export default App
