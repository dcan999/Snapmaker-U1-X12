import { type CanDeviceId, type McuRow, type McuState, type UsbHubRow, useMcuDiagnostics } from './useMcuDiagnostics'

const labels: Record<McuState, string> = {
  connected: 'OK', warning: 'Link warn', missing: 'Missing', disabled: 'Off',
  not_configured: 'No config', unknown: 'Unknown', fault: 'Fault', stale: 'Stale',
}
const marks: Record<McuState, string> = {
  connected: '✓', warning: '!', missing: '×', disabled: '—', not_configured: '—', unknown: '?', fault: '×', stale: '?',
}
type Tile = {
  name: string; kind: 'mcu' | 'usb-hub' | 'can-interface' | 'can-drive'
  state: McuState; connected: boolean | null; reason: string
}

const mcuKey = (row: McuRow) => (row.object ?? row.id).toLowerCase()

function unknownTile(name: string, kind: Tile['kind'], reason: string): Tile {
  return { name, kind, state: 'unknown', connected: null, reason }
}

function mcuTile(name: string, row?: McuRow): Tile {
  return row ? { ...row, name, kind: 'mcu' } : unknownTile(name, 'mcu', 'MCU status unavailable')
}

function hubTile(name: string, row?: UsbHubRow): Tile {
  if (!row) return unknownTile(name, 'usb-hub', 'USB hub status unavailable')
  const details = row.speed_mbps != null && row.ports != null ? ` (${row.speed_mbps}M · ${row.ports}p)` : ''
  return { ...row, name, kind: 'usb-hub', reason: row.reason + details }
}

function Indicator({ tile, index }: { tile: Tile; index: number }) {
  let status = labels[tile.state]
  if (tile.kind === 'usb-hub' && tile.state === 'not_configured') status = 'Unbound'
  if ((tile.kind === 'can-drive' || tile.kind === 'can-interface') && tile.state === 'unknown') status = 'No data'
  if (tile.kind === 'can-drive' && tile.state === 'missing') status = 'No reply'
  const column = index % 7
  return <div className={`mcu-card mcu-${tile.state}`} role="listitem" data-kind={tile.kind} title={tile.reason}
    style={{ gridRow: 2 + 2 * Math.floor(index / 7), gridColumn: column < 3 ? column + 1 : column + 2 }}
    aria-label={`${tile.name}: ${status}`}>
    <div className="mcu-card-name">
      <span className="mcu-mark" aria-hidden="true">{marks[tile.state]}</span>
      <strong>{tile.name}</strong>
    </div>
    <b>{status}</b>
  </div>
}

export function McuDiagnostics({ onBack }: { onBack: () => void }) {
  const { snapshot, error } = useMcuDiagnostics()
  const rows = snapshot?.rows ?? []
  const boards = new Map(rows.filter(row => row.tool_id == null).map(row => [mcuKey(row), row]))
  const tools = new Map(rows.filter(row => row.tool_id != null).map(row => [row.tool_id, row]))
  const toolTile = (toolId: number) => mcuTile(`T${toolId + 1}`, tools.get(toolId))
  const [hub1, hub2] = snapshot?.usb_hubs ?? []
  const canTile = (name: CanDeviceId): Tile => {
    const kind = name === 'UCAN' ? 'can-interface' : 'can-drive'
    const row = snapshot?.can_devices?.[name]
    if (!row) return unknownTile(name, kind, 'Waiting for CAN status from the dock controller')
    const connected = ['connected', 'warning'].includes(row.state) ? true
      : ['missing', 'disabled', 'fault'].includes(row.state) ? false : null
    return { ...row, name, kind, connected }
  }
  const tiles = [
    canTile('UCAN'), hubTile('HUB1', hub1), hubTile('HUB2', hub2),
    toolTile(0), toolTile(1), toolTile(2), toolTile(3),
    mcuTile('AH2', boards.get('mcu ahub')), canTile('D2RD'), canTile('D2LD'),
    toolTile(4), toolTile(5), toolTile(6), toolTile(7),
    mcuTile('AH3', boards.get('mcu ahub2')), canTile('D3RD'), canTile('D3LD'),
    toolTile(8), toolTile(9), toolTile(10), toolTile(11),
  ]
  const connected = tiles.filter(tile => tile.connected === true).length
  const disconnected = tiles.filter(tile => tile.connected === false).length
  const unconfirmed = tiles.length - connected - disconnected
  const counts = [disconnected && `${disconnected} not connected`, unconfirmed && `${unconfirmed} unconfirmed`]
    .filter(Boolean).join(' · ') || 'All devices online'
  const online = snapshot?.live && !error
  const summary = snapshot && snapshot.printer_state !== 'unavailable'
    ? `Klipper ${snapshot.printer_state}` : error ? 'Hardware status unavailable' : 'Reading hardware status…'
  return <div className="mcu-page">
    <header className="mcu-header">
      <button onClick={onBack} aria-label="Back to Maintenance">‹ Back</button>
      <div><small>U1-X12</small><h1>X12 Diagnostics</h1></div>
      <span className="mcu-count">{online ? connected : '—'}/{tiles.length}<small>Devices online</small></span>
    </header>
    <div className={`mcu-summary${error ? ' unavailable' : ''}`} role="status" aria-live="polite">
      <strong>{summary}</strong>
      <span>{error ?? (snapshot ? counts : '')}</span>
    </div>
    <div className="mcu-grid" role="list" aria-label="X12 hardware connection status">
      <span className="mcu-group-label mcu-hardware-label" aria-hidden="true">Hardware</span>
      <span className="mcu-group-label mcu-toolheads-label" aria-hidden="true">Toolheads</span>
      <span className="mcu-grid-divider" aria-hidden="true" />
      <span className="mcu-dock-divider" style={{ gridRow: 3 }} aria-hidden="true">Dock 2</span>
      <span className="mcu-dock-divider" style={{ gridRow: 5 }} aria-hidden="true">Dock 3</span>
      {tiles.map((tile, index) => <Indicator key={tile.name} tile={tile} index={index} />)}
    </div>
  </div>
}
