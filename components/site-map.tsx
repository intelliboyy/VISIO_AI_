'use client'

import { USE_MOCK } from '@/lib/mock/cameras'
import { useMemo, useRef, useState } from 'react'
import { useRouter } from 'next/navigation'
import { Camera, ChevronDown, ExternalLink, MapPin, Minus, Plus, RefreshCw, Search, Upload, X } from 'lucide-react'
import { type CameraStatus } from '@/lib/mock/cameras'
import { useCameraStore } from '@/lib/stores/camera-store'
import { effectiveGroupIds, useGroupStore } from '@/lib/stores/group-store'
import { getDefaultCameraPosition, useMapStore, type CameraPosition, type FloorId } from '@/lib/stores/map-store'
import './operations-pages.css'

const NO_SITE = 'Unspecified site'
const floors: { id: FloorId; label: string }[] = [{ id: 'G', label: 'Ground floor' }, { id: '1', label: 'Level 1' }, { id: '2', label: 'Level 2' }]
const statusOptions: { id: CameraStatus | 'all'; label: string }[] = [{ id: 'all', label: 'All statuses' }, { id: 'online', label: 'Online' }, { id: 'degraded', label: 'Degraded' }, { id: 'offline', label: 'Offline' }]

export default function SiteMap() {
  const router = useRouter()
  const stageRef = useRef<HTMLDivElement>(null)
  const dragRef = useRef<{ id: string; position: CameraPosition } | null>(null)
  const dragged = useRef(false)
  const cameras = useCameraStore((state) => state.cameras)
  const sites = useMemo(() => [...new Set(cameras.map((camera) => camera.area || NO_SITE))], [cameras])
  const groups = useGroupStore((state) => state.groups)
  const assignments = useGroupStore((state) => state.assignments)
  const positions = useMapStore((state) => state.positions)
  const floorplanDataUrl = useMapStore((state) => state.floorplanDataUrl)
  const setPosition = useMapStore((state) => state.setPosition)
  const setFloorplan = useMapStore((state) => state.setFloorplan)
  const resetPositions = useMapStore((state) => state.resetPositions)
  const [chosenSite, setSite] = useState('')
  const site = sites.includes(chosenSite) ? chosenSite : (sites[0] ?? NO_SITE)         // always a site that has cameras
  const [floor, setFloor] = useState<FloorId>('G')
  const [status, setStatus] = useState<CameraStatus | 'all'>('all')
  const [groupId, setGroupId] = useState('all')
  const [query, setQuery] = useState('')
  const [selectedCameraId, setSelectedCameraId] = useState<string | null>(null)
  const [dragPosition, setDragPosition] = useState<CameraPosition | null>(null)
  const [zoom, setZoom] = useState(1)
  const [uploadError, setUploadError] = useState('')

  const positionByCamera = useMemo(() => new Map(cameras.map((camera, index) => [camera.id, positions[camera.id] ?? getDefaultCameraPosition(index)])), [cameras, positions])
  const visibleCameras = useMemo(() => cameras.filter((camera) => {
    const position = positionByCamera.get(camera.id)
    return (camera.area || NO_SITE) === site
      && position?.floor === floor
      && (status === 'all' || camera.status === status)
      && (groupId === 'all' || effectiveGroupIds(camera, assignments, groups).includes(groupId))
      && `${camera.id} ${camera.name}`.toLowerCase().includes(query.toLowerCase())
  }), [assignments, floor, groupId, groups, positionByCamera, query, site, status, cameras])
  const selectedCamera = cameras.find((camera) => camera.id === selectedCameraId) ?? null
  const selectedPosition = selectedCamera ? (dragPosition && dragRef.current?.id === selectedCamera.id ? dragPosition : positionByCamera.get(selectedCamera.id) ?? null) : null

  const handlePointerDown = (event: React.PointerEvent<HTMLButtonElement>, cameraId: string) => {
    event.preventDefault()
    event.stopPropagation()
    event.currentTarget.setPointerCapture(event.pointerId)
    const position = positionByCamera.get(cameraId)
    if (!position) return
    dragRef.current = { id: cameraId, position }
    dragged.current = false
    setSelectedCameraId(cameraId)
  }

  const handlePointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const current = dragRef.current
    const rect = stageRef.current?.getBoundingClientRect()
    if (!current || !rect) return
    dragged.current = true
    const position = {
      ...current.position,
      x: Math.max(4, Math.min(96, ((event.clientX - rect.left) / rect.width) * 100)),
      y: Math.max(5, Math.min(95, ((event.clientY - rect.top) / rect.height) * 100)),
    }
    dragRef.current = { ...current, position }
    setDragPosition(position)
  }

  const handlePointerUp = () => {
    const current = dragRef.current
    if (current) setPosition(current.id, current.position)
    dragRef.current = null
    setDragPosition(null)
    window.setTimeout(() => { dragged.current = false }, 0)
  }

  const uploadFloorplan = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    if (!file) return
    if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) {
      setUploadError('Choose a PNG, JPG, or WebP image.')
      event.target.value = ''
      return
    }
    if (file.size > 2_000_000) {
      setUploadError('Floor plans must be smaller than 2 MB.')
      event.target.value = ''
      return
    }
    const reader = new FileReader()
    reader.onload = () => {
      if (typeof reader.result === 'string') {
        setFloorplan(reader.result)
        setUploadError('')
      }
    }
    reader.onerror = () => setUploadError('The selected floor plan could not be read.')
    reader.readAsDataURL(file)
    event.target.value = ''
  }

  return <div className="site-page">
    <div className="ops-content map-content">
      <div className="ops-heading map-heading">
        <div><div className="ops-eyebrow">FACILITY OVERVIEW <span>·</span> CAMERA LOCATIONS</div><h1>Site map</h1><p>Drag camera markers to refine placement. Positions are saved in this {USE_MOCK ? 'demo workspace' : 'browser'}.</p></div>
        <div className="map-heading-actions"><label className="ops-secondary upload-floorplan"><Upload size={14} />{floorplanDataUrl ? 'Replace floor plan' : 'Upload floor plan'}<input type="file" accept="image/png,image/jpeg,image/webp" onChange={uploadFloorplan} aria-label="Upload floor plan image" /></label><button className="ops-secondary" onClick={() => resetPositions()}><RefreshCw size={14} />Reset positions</button></div>
      </div>
      {uploadError && <div className="map-upload-error" role="alert">{uploadError}<button aria-label="Dismiss upload error" onClick={() => setUploadError('')}><X size={14} /></button></div>}
      <div className="map-toolbar">
        <label className="map-select"><span>Site</span><select aria-label="Select site" value={site} onChange={(event) => setSite(event.target.value)}>{sites.map((name) => <option key={name}>{name}</option>)}</select><ChevronDown size={13} /></label>
        <div className="map-floor-tabs" role="tablist" aria-label="Select floor">{floors.map((item) => <button key={item.id} role="tab" aria-selected={floor === item.id} className={floor === item.id ? 'is-active' : ''} onClick={() => setFloor(item.id)}>{item.label}</button>)}</div>
        <div className="map-toolbar-spacer" />
        <label className="ops-search map-search"><Search size={14} /><input aria-label="Search site cameras" placeholder="Search cameras" value={query} onChange={(event) => setQuery(event.target.value)} /></label>
        <select className="map-filter" aria-label="Filter by group" value={groupId} onChange={(event) => setGroupId(event.target.value)}><option value="all">All groups</option>{groups.map((group) => <option key={group.id} value={group.id}>{group.name}</option>)}</select>
        <select className="map-filter" aria-label="Filter by status" value={status} onChange={(event) => setStatus(event.target.value as CameraStatus | 'all')}>{statusOptions.map((option) => <option key={option.id} value={option.id}>{option.label}</option>)}</select>
        <div className="map-zoom-controls"><button aria-label="Zoom out" disabled={zoom <= 0.8} onClick={() => setZoom((value) => Math.max(0.8, Number((value - 0.1).toFixed(1))))}><Minus size={14} /></button><span>{Math.round(zoom * 100)}%</span><button aria-label="Zoom in" disabled={zoom >= 1.4} onClick={() => setZoom((value) => Math.min(1.4, Number((value + 0.1).toFixed(1))))}><Plus size={14} /></button></div>
      </div>
      <div className="map-workspace">
        <section className="map-panel" aria-label="Interactive camera floor plan">
          <div className="map-panel-head"><div><span className="map-site-marker"><MapPin size={14} /></span><div><b>{site}</b><small>{floors.find((item) => item.id === floor)?.label} · {visibleCameras.length} cameras visible</small></div></div><span className="map-drag-hint">Drag markers to reposition</span></div>
          <div className="site-map-viewport"><div className="site-map-canvas" ref={stageRef} onPointerMove={handlePointerMove} onPointerUp={handlePointerUp} onPointerCancel={handlePointerUp} style={{ transform: `scale(${zoom})` }}>
            {floorplanDataUrl ? <img className="site-map-image" src={floorplanDataUrl} alt={`${site} floor plan`} draggable={false} /> : <div className="floorplan-schematic" aria-label="Illustrated facility floor plan">
              <div className="floor-zone floor-control"><span>CONTROL ROOM</span><small>SECURE</small></div><div className="floor-zone floor-office"><span>OFFICES</span><small>ADMIN</small></div><div className="floor-zone floor-storage"><span>STORAGE</span><small>RACK A</small></div><div className="floor-zone floor-production"><span>PRODUCTION</span><small>LINE 01–04</small></div><div className="floor-zone floor-loading"><span>LOADING DOCK</span><small>DOCKS 01–08</small></div><div className="floor-zone floor-yard"><span>YARD ACCESS</span><small>PERIMETER</small></div><div className="floor-corridor corridor-one" /><div className="floor-corridor corridor-two" /><div className="floor-corridor corridor-three" /><div className="floor-entrance">MAIN ENTRANCE</div>
            </div>}
            {visibleCameras.map((camera) => {
              const position = dragPosition && dragRef.current?.id === camera.id ? dragPosition : positionByCamera.get(camera.id)
              if (!position) return null
              const assignedGroup = groups.find((group) => effectiveGroupIds(camera, assignments, groups).includes(group.id))
              return <button key={camera.id} className={`map-camera-marker status-${camera.status}${selectedCameraId === camera.id ? ' is-selected' : ''}${dragRef.current?.id === camera.id ? ' is-dragging' : ''}`} style={{ left: `${position.x}%`, top: `${position.y}%` }} onPointerDown={(event) => handlePointerDown(event, camera.id)} onPointerUp={handlePointerUp} onClick={() => { if (!dragged.current) setSelectedCameraId(camera.id) }} aria-label={`${camera.id}, ${camera.name}, ${camera.status}. Drag to reposition.`} aria-pressed={selectedCameraId === camera.id}><span className="map-marker-icon"><Camera size={13} /></span><span className="map-marker-label">{camera.id}</span><span className="map-marker-tooltip">{camera.name}<small>{assignedGroup?.name ?? 'Unassigned'} · {camera.status}</small></span></button>
            })}
            {!visibleCameras.length && <div className="map-no-results"><Search size={18} /><b>No cameras on this floor</b><span>Try another floor or filter.</span></div>}
          </div></div>
          <div className="map-legend"><span><i className="status-online" />Online</span><span><i className="status-degraded" />Degraded</span><span><i className="status-offline" />Offline</span><span className="map-legend-note">{cameras.filter((camera) => (camera.area || NO_SITE) === site).length} total cameras at site</span></div>
        </section>
        <aside className="map-camera-panel">
          <div className="map-camera-panel-head"><div><h2>{selectedCamera ? 'Camera details' : 'Cameras'}</h2><p>{selectedCamera ? selectedCamera.id : `${visibleCameras.length} on this floor`}</p></div>{selectedCamera && <button className="ops-icon-button" aria-label="Clear selection" onClick={() => setSelectedCameraId(null)}><X size={15} /></button>}</div>
          {selectedCamera && selectedPosition ? <div className="map-selected-camera"><span className={`map-selected-camera-icon status-${selectedCamera.status}`}><Camera size={18} /></span><h3>{selectedCamera.name}</h3><p>{selectedCamera.area} · {groups.filter((group) => effectiveGroupIds(selectedCamera, assignments, groups).includes(group.id)).map((group) => group.name).join(', ') || 'Unassigned'}</p><div className={`map-status-chip status-${selectedCamera.status}`}><i />{selectedCamera.status}</div><div className="map-selected-coordinates"><span>MAP POSITION</span><b>{Math.round(selectedPosition.x)}% <i>×</i> {Math.round(selectedPosition.y)}%</b></div><button className="ops-primary map-open-camera" onClick={() => router.push(`/monitor?focus=${encodeURIComponent(selectedCamera.id)}`)}><ExternalLink size={14} />Open live focus</button></div> : <div className="map-camera-list">{visibleCameras.slice(0, 40).map((camera) => <button key={camera.id} className={selectedCameraId === camera.id ? 'is-selected' : ''} onClick={() => setSelectedCameraId(camera.id)}><span className={`status-led ${camera.status}`} /><span><b>{camera.name}</b><small>{camera.id} · {groups.find((group) => effectiveGroupIds(camera, assignments, groups).includes(group.id))?.name ?? 'Unassigned'}</small></span><ChevronDown size={13} /></button>)}{visibleCameras.length > 40 && <p className="map-list-overflow">Showing 40 of {visibleCameras.length}. Use search to narrow the list.</p>}</div>}
          <div className="map-panel-foot"><span><i />Position changes saved</span><span>Floor {floor}</span></div>
        </aside>
      </div>
    </div>
  </div>
}
