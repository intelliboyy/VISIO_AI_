'use client'

import { useCan } from '@/lib/services/auth'
import { useEffect, useMemo, useRef, useState, type ChangeEvent } from 'react'
import dynamic from 'next/dynamic'
import { useRouter, useSearchParams } from 'next/navigation'
import { useDialog, useDismiss } from '@/components/ui/use-dismiss'
import { useReleaseImage } from '@/components/ui/use-release-image'
import { Activity, ArrowDownToLine, ArrowLeft, ArrowRight, ArrowUpDown, Camera as CameraIcon, Check, ChevronDown, CircleAlert, FileUp, Filter, List, LoaderCircle, MoreHorizontal, Plus, RefreshCw, Search, SlidersHorizontal, Table2, Tags, Trash2, Video, X } from 'lucide-react'
import type { CameraSavePayload } from '@/components/camera-editor'
import { type Camera, type CameraStatus } from '@/lib/mock/cameras'
import type { CameraInput } from '@/lib/services/cameras'
import { useCameraStore } from '@/lib/stores/camera-store'
import { effectiveGroupIds, useGroupStore } from '@/lib/stores/group-store'
import { useWallStore } from '@/lib/stores/wall-store'
import './camera-editor.css'          // shared camera buttons (page and editor)
import './camera-admin.css'

const CameraEditor = dynamic(() => import('@/components/camera-editor'), { ssr: false })
const PAGE_SIZE = 50

type SortKey = 'id' | 'name' | 'group' | 'status' | 'source_type'
type CSVRow = { values: string[]; valid: boolean; message: string }
const headers = ['id', 'name', 'source_type', 'source_uri', 'group', 'area', 'tags']
const statusText: Record<CameraStatus, string> = { online: 'Online', degraded: 'Degraded', offline: 'Offline', connecting: 'Connecting' }

function readCsv(text: string): string[][] {
  const rows: string[][] = []
  let row: string[] = []
  let cell = ''
  let quoted = false
  for (let index = 0; index < text.length; index += 1) {
    const char = text[index]
    if (char === '"' && quoted && text[index + 1] === '"') { cell += '"'; index += 1 }
    else if (char === '"') quoted = !quoted
    else if (char === ',' && !quoted) { row.push(cell.trim()); cell = '' }
    else if ((char === '\n' || char === '\r') && !quoted) {
      if (char === '\r' && text[index + 1] === '\n') index += 1
      row.push(cell.trim()); cell = ''
      if (row.some(Boolean)) rows.push(row)
      row = []
    } else cell += char
  }
  row.push(cell.trim())
  if (row.some(Boolean)) rows.push(row)
  return rows
}

function escapeCsv(value: string): string {
  const safe = /^[=+\-@]/.test(value) ? `'${value}` : value
  return `"${safe.replace(/"/g, '""')}"`
}

function downloadCsv(filename: string, rows: string[][]): void {
  const blob = new Blob([rows.map((row) => row.map(escapeCsv).join(',')).join('\r\n')], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  URL.revokeObjectURL(url)
}

function CameraThumb({ camera }: { camera: Camera }) {
  const [failed, setFailed] = useState(false)
  const image = useRef<HTMLImageElement>(null)
  const show = Boolean(camera.stream.tile_snapshot_url) && camera.enabled !== false && camera.status !== 'offline' && !failed
  useReleaseImage(image, show)
  if (show) {
    return <div className="admin-thumb"><img ref={image} src={camera.stream.tile_snapshot_url} alt="" loading="lazy" onError={() => setFailed(true)} style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'cover' }} /><span>{camera.id}</span></div>
  }
  const colors: Record<Camera['scene'], string> = { gate: '#364b4e', warehouse: '#3b4644', yard: '#465043', corridor: '#394344', weighbridge: '#4d4c42', boiler: '#4a403a', loading: '#42454a' }
  return <div className="admin-thumb" style={{ background: `linear-gradient(160deg,${colors[camera.scene]},#10161c)` }}><Video /><span>{camera.id}</span></div>
}

function ImportDialog({ onClose, onImport, currentCameras }: { onClose: () => void; onImport: (rows: CameraInput[]) => Promise<{ added: number; failed: { row: number; message: string }[] }>; currentCameras: Camera[] }) {
  const [fileName, setFileName] = useState('')
  const [rows, setRows] = useState<CSVRow[]>([])
  const [report, setReport] = useState<{ added: number; skipped: number; failed: { row: number; message: string }[] } | null>(null)
  const [importing, setImporting] = useState(false)
  const [policy, setPolicy] = useState<'skip' | 'abort'>('skip')
  const [error, setError] = useState('')
  useDialog(onClose)

  const onFile = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    if (!file) return
    setFileName(file.name)
    setReport(null)
    const reader = new FileReader()
    reader.onload = () => {
      const parsed = readCsv(String(reader.result ?? ''))
      if (!parsed.length) { setError('This file has no data rows.'); setRows([]); return }
      const first = parsed[0].map((value) => value.toLowerCase())
      const data = first.includes('id') && first.includes('name') ? parsed.slice(1) : parsed
      const ids = new Set(currentCameras.map((camera) => camera.id.toLowerCase()))
      const checked = data.map((values): CSVRow => {
        const [id = '', name = '', type = 'rtsp', uri = '', group = '', area = '', tags = ''] = values
        if (!id.trim() || !name.trim()) return { values, valid: false, message: 'Camera ID and name are required.' }
        if (ids.has(id.toLowerCase())) return { values, valid: false, message: 'Camera ID already exists.' }
        if (!['rtsp', 'usb', 'file'].includes(type.toLowerCase())) return { values, valid: false, message: 'Source type must be rtsp, usb or file.' }
        if (type.toLowerCase() === 'rtsp' && !uri.toLowerCase().startsWith('rtsp://')) return { values, valid: false, message: 'RTSP source must start with rtsp://.' }
        if (type.toLowerCase() === 'usb' && !/^\/dev\/video\d+$/.test(uri)) return { values, valid: false, message: 'USB source must be a device path like /dev/video0.' }
        ids.add(id.toLowerCase())
        return { values: [id, name, type.toLowerCase(), uri, group, area, tags], valid: true, message: 'Ready to import' }
      })
      setRows(checked)
      setError('')
    }
    reader.onerror = () => setError('Unable to read this file. Try a UTF-8 CSV export.')
    reader.readAsText(file)
  }

  const performImport = async () => {
    if (policy === 'abort' && rows.some((row) => !row.valid)) return
    const validRows = rows.filter((row) => row.valid)
    const inputs = validRows.map(({ values }): CameraInput => {
      const [id, name, type, uri, group, area, tags] = values
      const sourceType = type as Camera['source_type']
      const source: CameraInput = sourceType === 'rtsp' ? { source_type: 'rtsp', source_uri: uri }
        : sourceType === 'usb' ? { source_type: 'usb', usb: { device: uri, width: 1280, height: 720, fps: 30 } }
        : { source_type: 'file', file: { path: uri.replace(/^file:\/\//, ''), loop: true } }
      return { id, name, group, area, tags: tags.split(';').flatMap((item) => item.split(',')).map((item) => item.trim()).filter(Boolean), ...source }
    })
    setImporting(true)
    try {
      const result = inputs.length ? await onImport(inputs) : { added: 0, failed: [] }
      setReport({ added: result.added, skipped: rows.length - result.added, failed: result.failed })
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Import failed')
    } finally {
      setImporting(false)
    }
  }

  return <div className="import-backdrop" role="presentation" onClick={onClose}><section className="import-modal" role="dialog" aria-modal="true" aria-labelledby="import-title" onClick={(event) => event.stopPropagation()}>
    <header className="import-head"><div><span className="admin-eyebrow">BULK OPERATIONS</span><h2 id="import-title">Import cameras</h2></div><button className="admin-icon-button" aria-label="Close import dialog" onClick={onClose}><X /></button></header>
    {!report ? <div className="import-body"><p>Upload a CSV with camera IDs, names, source type and URI. Import is validated in your browser.</p><label className="csv-upload"><FileUp /><b>{fileName || 'Choose a CSV file'}</b><span>Drag a file here, or browse · up to 5 MB</span><input type="file" accept=".csv,text/csv" onChange={onFile} /></label><button className="admin-text-button" onClick={() => downloadCsv('camera-import-template.csv', [headers, ['CAM-101', 'North Entrance', 'rtsp', 'rtsp://192.168.1.50:554/stream', 'Gate A', 'North Campus', 'perimeter;safety']])}><ArrowDownToLine /> Download template CSV</button>
      {error && <p className="import-error"><CircleAlert />{error}</p>}
      {rows.length > 0 && <><div className="import-summary"><b>{rows.filter((row) => row.valid).length} ready</b><span>{rows.filter((row) => !row.valid).length} invalid</span><label>On errors <select value={policy} onChange={(event) => setPolicy(event.target.value as 'skip' | 'abort')}><option value="skip">Skip invalid rows</option><option value="abort">Abort entire import</option></select></label></div><div className="import-preview"><table><thead><tr><th>Result</th><th>ID</th><th>Name</th><th>Source</th><th>Validation</th></tr></thead><tbody>{rows.slice(0, 12).map((row, index) => <tr key={`${row.values[0]}-${index}`}><td>{row.valid ? <Check className="csv-good" /> : <X className="csv-bad" />}</td><td>{row.values[0]}</td><td>{row.values[1]}</td><td>{row.values[2]}</td><td>{row.message}</td></tr>)}</tbody></table>{rows.length > 12 && <small>Showing first 12 of {rows.length} rows.</small>}</div></>}
      </div> : <div className="import-report"><div><Check /><b>Import complete</b></div><p>{report.added} cameras added · {report.skipped} skipped</p>{report.failed.length > 0 && <ul className="import-failures">{report.failed.slice(0, 8).map((item) => <li key={item.row}>Row {item.row + 1}: {item.message}</li>)}</ul>}<button className="camera-primary-button" onClick={onClose}>Done</button></div>}
    {!report && <footer className="import-footer"><button className="camera-secondary-button" onClick={onClose}>Cancel</button><button className="camera-primary-button" disabled={importing || !rows.length || !rows.some((row) => row.valid) || (policy === 'abort' && rows.some((row) => !row.valid))} onClick={() => void performImport()}>{importing ? <LoaderCircle className="spin" /> : <FileUp />}Import {rows.filter((row) => row.valid).length || ''} cameras</button></footer>}
  </section></div>
}

export default function CameraAdmin() {
  const canManage = useCan('admin')                        // changing cameras: administrators (the server enforces it too)
  const router = useRouter()
  const requestedId = useSearchParams().get('camera')
  const cameras = useCameraStore((state) => state.cameras)
  const createCamera = useCameraStore((state) => state.create)
  const updateCamera = useCameraStore((state) => state.update)
  const removeCameras = useCameraStore((state) => state.remove)
  const bulkCreate = useCameraStore((state) => state.bulkCreate)
  const refreshCameras = useCameraStore((state) => state.refresh)
  const camerasLoaded = useCameraStore((state) => state.loaded)
  const camerasError = useCameraStore((state) => state.error)
  const groupDefinitions = useGroupStore((state) => state.groups)
  const groupAssignments = useGroupStore((state) => state.assignments)
  const assignCamera = useGroupStore((state) => state.assignCamera)
  const createGroup = useGroupStore((state) => state.createGroup)
  const groupNameById = useMemo(() => new Map(groupDefinitions.map((item) => [item.id, item.name])), [groupDefinitions])
  const displayCameras = useMemo(() => cameras.map((camera) => ({ ...camera, group: effectiveGroupIds(camera, groupAssignments, groupDefinitions).map((id) => groupNameById.get(id)).filter(Boolean).join(', ') || 'Unassigned' })), [cameras, groupAssignments, groupDefinitions, groupNameById])
  const [search, setSearch] = useState('')
  const [status, setStatus] = useState('all')
  const [group, setGroup] = useState('all')
  const [view, setView] = useState<'table' | 'cards'>('table')
  const [sort, setSort] = useState<{ key: SortKey; descending: boolean }>({ key: 'id', descending: false })
  const [selected, setSelected] = useState<string[]>([])
  const [editing, setEditing] = useState<Camera | 'new' | null>(null)
  const [importing, setImporting] = useState(false)
  const [toast, setToast] = useState('')
  const [busy, setBusy] = useState(false)
  const [bulkGroup, setBulkGroup] = useState('')
  const [bulkTag, setBulkTag] = useState('')
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [deleteText, setDeleteText] = useState('')
  const [columnsOpen, setColumnsOpen] = useState(false)
  const [columns, setColumns] = useState<string[]>(['thumb', 'id', 'name', 'group', 'source_type', 'source_uri', 'status', 'resolution', 'fps', 'codec', 'has_substream', 'analytics', 'last_seen'])
  const saveView = useWallStore((state) => state.saveView)
  const loadView = useWallStore((state) => state.loadView)
  const [page, setPage] = useState(0)
  const columnsRef = useDismiss<HTMLDivElement>(columnsOpen, () => setColumnsOpen(false))
  useDialog(() => setConfirmDelete(false), confirmDelete)

  // Deep link (?camera=ID, e.g. "Camera details" on the live wall): open that camera once it is known.
  const requested = requestedId ? cameras.find((camera) => camera.id === requestedId) : undefined
  const [handled, setHandled] = useState<string | null>(null)
  useEffect(() => {
    if (!requestedId || handled === requestedId || !requested) return
    setHandled(requestedId)
    if (canManage) setEditing(requested)
    else setSearch(requested.id)
  }, [requestedId, requested, handled, canManage])
  const closeEditor = () => { setEditing(null); if (requestedId) router.replace('/cameras') }
  const openCamera = (camera: Camera) => {
    if (canManage) setEditing(cameras.find((item) => item.id === camera.id) ?? camera)      // the server's record, not the display copy
    else router.push(`/monitor?focus=${encodeURIComponent(camera.id)}`)
  }

  const filtered = useMemo(() => displayCameras.filter((camera) => (status === 'all' || camera.status === status) && (group === 'all' || camera.group.split(', ').includes(group)) && (!search || `${camera.name} ${camera.id} ${camera.area} ${camera.group} ${camera.tags.join(' ')} ${camera.source_uri}`.toLowerCase().includes(search.toLowerCase()))).sort((a, b) => {
    const av = String(a[sort.key] ?? '')
    const bv = String(b[sort.key] ?? '')
    return av.localeCompare(bv, undefined, { numeric: true }) * (sort.descending ? -1 : 1)
  }), [displayCameras, group, search, sort, status])
  const groups = useMemo(() => Array.from(new Set([...groupDefinitions.map((item) => item.name), ...displayCameras.flatMap((camera) => camera.group.split(', '))])), [displayCameras, groupDefinitions])
  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE))
  const safePage = Math.min(page, pageCount - 1)
  const rows = filtered.slice(safePage * PAGE_SIZE, (safePage + 1) * PAGE_SIZE)
  useEffect(() => setPage(0), [search, status, group, sort])
  const selectedCameras = displayCameras.filter((camera) => selected.includes(camera.id))
  const allVisibleSelected = filtered.length > 0 && filtered.every((camera) => selected.includes(camera.id))
  const notify = (message: string) => { setToast(message); window.setTimeout(() => setToast(''), 2600) }

  const commitCamera = async ({ input, groupIds }: CameraSavePayload) => {
    const oldId = editing !== 'new' && editing ? editing.id : null
    const camera = oldId ? await updateCamera(oldId, input) : await createCamera(input)  // throws → editor shows the error
    if (oldId && oldId !== camera.id) assignCamera(oldId, [])
    assignCamera(camera.id, groupIds)
    setSelected((items) => oldId ? items.map((id) => id === oldId ? camera.id : id) : items)
    closeEditor()
    notify(oldId ? 'Camera updated' : `${camera.id} added`)
  }

  const deleteCameras = async (ids: string[]) => {
    if (!ids.length) return
    const { removed, failed } = await removeCameras(ids)
    removed.forEach((id) => assignCamera(id, []))
    setSelected((items) => items.filter((id) => !removed.includes(id)))
    setConfirmDelete(false)
    setDeleteText('')
    setEditing(null)
    notify(failed.length ? `${removed.length} deleted · ${failed.length} failed` : `${removed.length} camera${removed.length === 1 ? '' : 's'} deleted`)
  }

  const importCameras = async (rows: CameraInput[]) => {
    const result = await bulkCreate(rows)
    const groupIds = new Map(groupDefinitions.map((item) => [item.name.toLowerCase(), item.id]))
    result.created.forEach((camera) => {
      const key = camera.group.trim().toLowerCase()
      if (!key) return
      let groupId = groupIds.get(key)
      if (!groupId) {
        groupId = createGroup({ name: camera.group.trim(), site: camera.area, description: `${camera.group.trim()} camera zone`, color: 'slate' })
        groupIds.set(key, groupId)
      }
      assignCamera(camera.id, groupId)
    })
    return { added: result.created.length, failed: result.failed.map((item) => ({ row: item.row, message: item.error.message })) }
  }

  const commitVideoBatch = async (rows: CameraInput[]) => {
    const report = await importCameras(rows)
    setEditing(null)
    notify(report.failed.length
      ? `${report.added} cameras added · ${report.failed.length} failed`
      : `${report.added} camera${report.added === 1 ? '' : 's'} added`)
  }

  const toggleSort = (key: SortKey) => setSort((current) => ({ key, descending: current.key === key ? !current.descending : false }))
  const toggleSelected = (id: string) => setSelected((items) => items.includes(id) ? items.filter((item) => item !== id) : [...items, id])
  const exportCameras = () => downloadCsv('visio-it-cameras.csv', [headers, ...filtered.map((camera) => [camera.id, camera.name, camera.source_type, camera.source_uri, camera.group, camera.area, camera.tags.join(';')])])
  const openSelectedOnWall = () => {
    const id = `selected-${Date.now()}`
    saveView({ id, name: `Selected cameras (${selected.length})`, layout: selected.length <= 4 ? '2x2' : selected.length <= 9 ? '3x3' : '4x4', filter: 'all', query: '', group: 'all', sourceType: 'all', analyticsOnly: false, cameraIds: selected, isDefault: false })
    loadView(id)                                        // puts the selected cameras first, in this order
    router.push('/monitor')
  }

  const refreshStatus = async () => {
    setBusy(true)
    await refreshCameras()
    setBusy(false)
    notify(useCameraStore.getState().error ? 'Camera service unavailable' : 'Camera status refreshed')
  }

  const bulkAction = async (kind: 'group' | 'tag' | 'disable' | 'enable') => {
    const targets = cameras.filter((camera) => selected.includes(camera.id))
    const results = await Promise.allSettled(targets.map((camera) => {
      if (kind === 'group') return updateCamera(camera.id, { group: bulkGroup })
      if (kind === 'tag') return updateCamera(camera.id, { tags: [...new Set([...camera.tags, bulkTag.trim()])] })
      return updateCamera(camera.id, { enabled: kind === 'enable' })
    }))
    if (kind === 'group' && bulkGroup) {
      const targetGroup = groupDefinitions.find((item) => item.name === bulkGroup)
      if (targetGroup) selected.forEach((cameraId) => assignCamera(cameraId, targetGroup.id))
    }
    const failed = results.filter((r) => r.status === 'rejected').length
    const label = kind === 'disable' ? `${targets.length - failed} cameras disabled (streams stopped)` : kind === 'enable' ? `${targets.length - failed} cameras enabled` : kind === 'group' ? 'Group assigned' : 'Tag added'
    notify(failed ? `${label} · ${failed} failed` : label)
  }

  const pickImport = (event: ChangeEvent<HTMLInputElement>) => { if (event.target.files?.length) { setImporting(true); event.target.value = '' } }

  return <div className="camera-admin-page">
    <section className="admin-intro"><div><span className="admin-eyebrow">CONFIGURATION <b>·</b> CAMERAS</span><h1>Camera management</h1><p>Manage camera sources, groups, stream health and analytics settings.</p></div><div className="admin-header-actions">{canManage && <button className="admin-secondary-button" onClick={() => setImporting(true)}><FileUp />Bulk import</button>}<button className="admin-secondary-button" onClick={exportCameras}><ArrowDownToLine />Export CSV</button><button className="admin-secondary-button" onClick={() => void refreshStatus()} disabled={busy}>{busy ? <LoaderCircle className="spin" /> : <RefreshCw />} Refresh status</button>{canManage && <button className="camera-primary-button" onClick={() => setEditing('new')}><Plus /> Add camera</button>}</div></section>
    <section className="admin-kpis"><div><span>Total cameras</span><b>{cameras.length}</b><small>{groupDefinitions.length} group{groupDefinitions.length === 1 ? '' : 's'}</small></div><div><span>Online</span><b className="kpi-online">{cameras.filter((camera) => camera.status === 'online').length}</b><small>{cameras.length ? `${Math.round(cameras.filter((camera) => camera.status === 'online').length / cameras.length * 100)}% of cameras` : 'No cameras yet'}</small></div><div><span>Needs attention</span><b className="kpi-warning">{cameras.filter((camera) => camera.status !== 'online').length}</b><small>Not online</small></div><div><span>Analytics enabled</span><b>{cameras.filter((camera) => camera.analytics.mode !== 'none').length}</b><small>Assigned algorithms</small></div></section>
    <section className="admin-list-card"><div className="admin-list-toolbar"><div className="admin-search"><Search /><input aria-label="Search cameras" placeholder="Search ID, name, tag or IP…" value={search} onChange={(event) => setSearch(event.target.value)} /></div><label className="admin-filter"><Filter /><select aria-label="Filter by group" value={group} onChange={(event) => setGroup(event.target.value)}><option value="all">All groups</option>{groups.map((item) => <option key={item}>{item}</option>)}</select></label><label className="admin-filter"><Activity /><select aria-label="Filter by status" value={status} onChange={(event) => setStatus(event.target.value)}><option value="all">All status</option>{(['online', 'degraded', 'offline'] as const).map((item) => <option key={item} value={item}>{statusText[item]}</option>)}</select></label><div className="column-toggle-wrap" ref={columnsRef}><button className="admin-secondary-button" aria-expanded={columnsOpen} onClick={() => setColumnsOpen((value) => !value)}><SlidersHorizontal />Columns <ChevronDown /></button>{columnsOpen && <div className="column-menu">{[['thumb','Thumbnail'],['id','Camera ID'],['name','Name'],['group','Group'],['source_type','Source type'],['source_uri','Source URI'],['status','Status'],['resolution','Resolution'],['fps','FPS'],['codec','Codec'],['has_substream','Sub-stream'],['analytics','Analytics'],['last_seen','Last seen']].map(([key,label]) => <label key={key}><input type="checkbox" checked={columns.includes(key)} onChange={() => setColumns((items) => items.includes(key) ? items.filter((item) => item !== key) : [...items, key])} />{label}</label>)}</div>}</div><div className="admin-view-toggle"><button className={view === 'table' ? 'active' : ''} title="Table view" aria-label="Table view" onClick={() => setView('table')}><Table2 /></button><button className={view === 'cards' ? 'active' : ''} title="Card view" aria-label="Card view" onClick={() => setView('cards')}><List /></button></div></div>
      {selected.length > 0 && <div className="bulk-toolbar"><b>{selected.length} selected</b>{canManage && <><label><select aria-label="Assign group" value={bulkGroup} onChange={(event) => setBulkGroup(event.target.value)}><option value="">Assign group…</option>{groups.map((item) => <option key={item}>{item}</option>)}</select><button disabled={!bulkGroup} onClick={() => void bulkAction('group')}>Apply</button></label><label><input aria-label="Add tag" placeholder="Add tag…" value={bulkTag} onChange={(event) => setBulkTag(event.target.value)} /><button disabled={!bulkTag.trim()} onClick={() => void bulkAction('tag')}><Tags />Tag</button></label></>}{canManage && <><button onClick={() => void bulkAction('disable')}><CircleAlert />Disable</button><button onClick={() => void bulkAction('enable')}><Check />Enable</button></>}<button onClick={openSelectedOnWall}><Video />Open selected in wall</button>{canManage && <button className="bulk-delete" onClick={() => setConfirmDelete(true)}><Trash2 />Delete</button>}<button className="admin-icon-button" aria-label="Clear selection" onClick={() => setSelected([])}><X /></button></div>}
      <div className="admin-table-scroll">{view === 'table' ? <table className="camera-table"><thead><tr><th><input type="checkbox" aria-label="Select all visible cameras" checked={allVisibleSelected} onChange={() => setSelected(allVisibleSelected ? selected.filter((id) => !filtered.some((camera) => camera.id === id)) : [...new Set([...selected, ...filtered.map((camera) => camera.id)])])} /></th>{columns.map((key) => <th key={key}>{key === 'thumb' ? '' : <button className="sort-header" onClick={() => ['id','name','group','status','source_type'].includes(key) && toggleSort(key as SortKey)}>{({ id:'ID',name:'Name',group:'Group',source_type:'Source',source_uri:'Source URI',status:'Status',resolution:'Resolution',fps:'FPS',codec:'Codec',has_substream:'Sub-stream',analytics:'Analytics',last_seen:'Last seen' } as Record<string,string>)[key] ?? key}<ArrowUpDown /></button>}</th>)}<th><span className="sr-only">Actions</span></th></tr></thead><tbody>{rows.length ? rows.map((camera) => <tr key={camera.id} onClick={() => openCamera(camera)}><td onClick={(event) => event.stopPropagation()}><input type="checkbox" aria-label={`Select ${camera.id}`} checked={selected.includes(camera.id)} onChange={() => toggleSelected(camera.id)} /></td>{columns.map((column) => <td key={column}>{column === 'thumb' ? <CameraThumb camera={camera} /> : column === 'id' ? <code>{camera.id}</code> : column === 'name' ? <span className="camera-name-cell">{camera.name}<small>{camera.tags.slice(0, 2).join(' · ')}</small></span> : column === 'group' ? camera.group : column === 'source_type' ? <span className="source-type">{camera.source_type === 'rtsp' ? '◉ RTSP' : camera.source_type === 'usb' ? '▣ USB' : '▶ File'}</span> : column === 'source_uri' ? <code className="uri-cell" title={camera.source_uri}>{camera.source_uri}</code> : column === 'status' ? <><span className={`camera-status-pill status-${camera.status}`} title={camera.status_reason ?? undefined}><i />{camera.enabled === false ? 'Disabled' : statusText[camera.status]}</span>{camera.enabled !== false && camera.status !== 'online' && camera.status_reason && <small className="status-reason">{camera.status_reason}</small>}{camera.transcoding_note && <small className="status-reason">{camera.transcoding_note}</small>}</> : column === 'resolution' ? camera.resolution ? `${camera.resolution.w} × ${camera.resolution.h}` : '—' : column === 'fps' ? camera.fps ? `${camera.fps} FPS` : '—' : column === 'codec' ? camera.codec ?? '—' : column === 'has_substream' ? camera.has_substream ? <Check className="substream-yes" /> : '—' : column === 'analytics' ? camera.analytics.algorithm ? <span className="analytics-pill">AI · {camera.analytics.algorithm}</span> : '—' : column === 'last_seen' ? camera.last_seen ? new Date(camera.last_seen).toLocaleString() : '—' : null}</td>)}<td><button className="admin-icon-button row-more" title={`${canManage ? 'Edit' : 'View'} ${camera.name}`} aria-label={`${canManage ? 'Edit' : 'View'} ${camera.name}`} onClick={(event) => { event.stopPropagation(); openCamera(camera) }}><MoreHorizontal /></button></td></tr>) : <tr><td colSpan={columns.length + 2}>{cameras.length === 0 ? <div className="admin-no-results"><CameraIcon /><b>{!camerasLoaded ? 'Loading cameras…' : camerasError ? 'Camera service unavailable' : 'No cameras registered yet'}</b><span>{camerasError ? `${camerasError}. Start the backend on port 8000.` : 'Add an RTSP, USB or file camera to get started.'}</span>{camerasLoaded && !camerasError && canManage && <button onClick={() => setEditing('new')}>Add camera</button>}</div> : <div className="admin-no-results"><Search /><b>No cameras match those filters</b><span>Try another query or clear the filters.</span><button onClick={() => { setSearch(''); setStatus('all'); setGroup('all') }}>Clear filters</button></div>}</td></tr>}</tbody></table> : <div className="camera-card-grid">{!rows.length && <div className="admin-no-results"><CameraIcon /><b>{cameras.length ? 'No cameras match those filters' : !camerasLoaded ? 'Loading cameras…' : 'No cameras registered yet'}</b></div>}{rows.map((camera) => <button className="camera-card" key={camera.id} onClick={() => openCamera(camera)}><CameraThumb camera={camera} /><div className="camera-card-copy"><span className={`camera-status-pill status-${camera.status}`}><i />{camera.enabled === false ? 'Disabled' : statusText[camera.status]}</span><b>{camera.name}</b><small>{camera.id} · {camera.group}</small>{camera.status !== 'online' && camera.status_reason && <small className="status-reason">{camera.status_reason}</small>}{camera.transcoding_note && <small className="status-reason">{camera.transcoding_note}</small>}<span className="card-res">{camera.resolution ? `${camera.resolution.w} × ${camera.resolution.h}` : 'Stream unavailable'}{camera.fps ? ` · ${camera.fps} FPS` : ''}</span></div></button>)}</div>}</div>
      <footer className="admin-pagination"><span>Showing <b>{rows.length ? safePage * PAGE_SIZE + 1 : 0}–{safePage * PAGE_SIZE + rows.length}</b> of <b>{filtered.length}</b> cameras</span>{pageCount > 1 && <div><button aria-label="Previous page" disabled={safePage === 0} onClick={() => setPage(safePage - 1)}><ArrowLeft /></button><span>{safePage + 1} / {pageCount}</span><button aria-label="Next page" disabled={safePage + 1 >= pageCount} onClick={() => setPage(safePage + 1)}><ArrowRight /></button></div>}</footer>
    </section>
    {editing && <CameraEditor camera={editing === 'new' ? undefined : editing} cameras={cameras} groups={groupDefinitions} selectedGroupIds={editing === 'new' ? [] : effectiveGroupIds(editing, groupAssignments, groupDefinitions)} onSave={commitCamera} onBatchSave={canManage ? commitVideoBatch : undefined} onDelete={editing !== 'new' ? (camera) => { if (window.confirm(`Delete ${camera.id}? Its stream is removed from the media server.`)) void deleteCameras([camera.id]) } : undefined} onClose={closeEditor} />}
    {importing && <ImportDialog currentCameras={cameras} onClose={() => setImporting(false)} onImport={importCameras} />}
    {confirmDelete && <div className="import-backdrop" role="presentation" onClick={() => setConfirmDelete(false)}><section className="delete-confirm" role="alertdialog" aria-modal="true" aria-labelledby="delete-title" onClick={(event) => event.stopPropagation()}><span className="delete-icon"><Trash2 /></span><h2 id="delete-title">Delete {selected.length} cameras?</h2><p>This removes the selected cameras and their media-server streams. This cannot be undone.</p><label>Type <b>{selected.length}</b> to confirm<input autoFocus inputMode="numeric" value={deleteText} onChange={(event) => setDeleteText(event.target.value)} /></label><div><button className="camera-secondary-button" onClick={() => setConfirmDelete(false)}>Cancel</button><button className="camera-danger-button" disabled={deleteText !== String(selected.length)} onClick={() => void deleteCameras(selected)}><Trash2 />Delete cameras</button></div></section></div>}
    {toast && <div className="admin-toast" role="status"><Check />{toast}</div>}
  </div>
}
