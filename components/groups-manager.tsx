'use client'

import { OrgName } from '@/components/profile-badges'
import { useDialog } from '@/components/ui/use-dismiss'
import { USE_MOCK } from '@/lib/mock/cameras'
import { useMemo, useState } from 'react'
import { Camera, Check, ChevronRight, Download, MapPin, Plus, Search, Trash2, Users, X } from 'lucide-react'
import type { Camera as CameraRecord } from '@/lib/mock/cameras'
import { useCameraStore } from '@/lib/stores/camera-store'
import { effectiveGroupIds, GROUP_COLORS as colors, useGroupStore } from '@/lib/stores/group-store'
import './operations-pages.css'

function downloadGroupCsv(name: string, cameras: CameraRecord[]) {
  const rows = [['Camera ID', 'Name', 'Site', 'Status'], ...cameras.map((camera) => [camera.id, camera.name, camera.area, camera.status])]
  const csv = rows.map((row) => row.map((cell) => `"${String(cell).replaceAll('"', '""')}"`).join(',')).join('\r\n')
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }))
  link.download = `${name.toLowerCase().replace(/[^a-z0-9]+/g, '-')}-cameras.csv`
  link.click()
  URL.revokeObjectURL(link.href)
}

export default function GroupsManager() {
  const cameras = useCameraStore((state) => state.cameras)
  const groups = useGroupStore((state) => state.groups)
  const assignments = useGroupStore((state) => state.assignments)
  const sites = useMemo(() => [...new Set(cameras.map((camera) => camera.area).filter(Boolean))], [cameras])
  const createGroup = useGroupStore((state) => state.createGroup)
  const updateGroup = useGroupStore((state) => state.updateGroup)
  const deleteGroup = useGroupStore((state) => state.deleteGroup)
  const assignCamera = useGroupStore((state) => state.assignCamera)
  const [activeId, setActiveId] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [siteFilter, setSiteFilter] = useState('all')
  const [cameraQuery, setCameraQuery] = useState('')
  const [showCreate, setShowCreate] = useState(false)
  const [draftName, setDraftName] = useState('')
  const [draftSite, setDraftSite] = useState('')
  const [draftDescription, setDraftDescription] = useState('')
  const [error, setError] = useState('')
  const [renaming, setRenaming] = useState(false)
  const [renameValue, setRenameValue] = useState('')

  const visibleGroups = useMemo(() => groups.filter((group) => (
    (siteFilter === 'all' || group.site === siteFilter)
    && `${group.name} ${group.description} ${group.site}`.toLowerCase().includes(query.toLowerCase())
  )), [groups, query, siteFilter])
  const activeGroup = groups.find((group) => group.id === activeId) ?? visibleGroups[0] ?? null
  // Which cameras each group holds: local assignments, else the camera's own group from the server.
  const membership = useMemo(() => new Map(cameras.map((camera) => [camera.id, effectiveGroupIds(camera, assignments, groups)])), [assignments, cameras, groups])
  const groupCameras = activeGroup ? cameras.filter((camera) => membership.get(camera.id)?.includes(activeGroup.id)) : []
  useDialog(() => setShowCreate(false), showCreate)
  /** Store a camera's current membership explicitly, so renaming or deleting a group keeps it. */
  const pinMembers = (groupId: string, without = false) => cameras.forEach((camera) => {
    const ids = membership.get(camera.id) ?? []
    if (ids.includes(groupId)) assignCamera(camera.id, without ? ids.filter((id) => id !== groupId) : ids)
  })
  const availableCameras = useMemo(() => cameras.filter((camera) => (
    `${camera.id} ${camera.name} ${camera.area}`.toLowerCase().includes(cameraQuery.toLowerCase())
  )), [cameraQuery, cameras])

  const submitGroup = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const name = draftName.trim()
    if (!name) return setError('Enter a group name.')
    if (groups.some((group) => group.name.toLowerCase() === name.toLowerCase())) return setError('A group with this name already exists.')
 const id = createGroup({ name, site: draftSite || sites[0] || '', description: draftDescription.trim() || `${name} camera zone`, color: colors[groups.length % colors.length] })
    setActiveId(id)
    setDraftName('')
    setDraftDescription('')
    setShowCreate(false)
    setError('')
  }

  const saveRename = () => {
    const name = renameValue.trim()
    if (!activeGroup || !name) return setError('Enter a group name.')
    if (groups.some((group) => group.id !== activeGroup.id && group.name.toLowerCase() === name.toLowerCase())) return setError('A group with this name already exists.')
    pinMembers(activeGroup.id)
    updateGroup(activeGroup.id, { name })
    setRenaming(false)
    setError('')
  }

  const startRename = () => {
    if (!activeGroup) return
    setRenameValue(activeGroup.name)
    setRenaming(true)
    setError('')
  }

  const removeGroup = () => {
    if (!activeGroup || !window.confirm(`Delete “${activeGroup.name}”? Cameras will be unassigned.`)) return
    pinMembers(activeGroup.id, true)
    deleteGroup(activeGroup.id)
    setActiveId(null)
    setError('')
  }

  return <div className="site-page">
    <div className="ops-content">
      <div className="ops-heading">
        <div><div className="ops-eyebrow">CAMERA ORGANIZATION <span>·</span> <OrgName /></div><h1>Groups & sites</h1><p>Organize camera coverage by site and operational zone.</p></div>
        <button className="ops-primary" onClick={() => { setShowCreate(true); setError('') }}><Plus size={15} />New group</button>
      </div>
      <section className="group-summary" aria-label="Group summary">
        <div><span className="ops-summary-icon"><Users size={17} /></span><div><b>{groups.length}</b><small>camera groups</small></div></div>
        <div><span className="ops-summary-icon"><Camera size={17} /></span><div><b>{[...membership.values()].filter((ids) => ids.length > 0).length}</b><small>assigned cameras</small></div></div>
        <div><span className="ops-summary-icon"><MapPin size={17} /></span><div><b>{sites.length}</b><small>active sites</small></div></div>
        <div className="group-summary-note"><i />{USE_MOCK ? 'Group changes are saved in this demo workspace.' : 'Group changes are saved in this browser.'}</div>
      </section>
      <div className="group-workspace">
        <section className="group-list-panel">
          <div className="group-list-heading"><div><h2>Camera groups</h2><p>{visibleGroups.length} groups</p></div><button className="ops-icon-button" aria-label="Create camera group" onClick={() => setShowCreate(true)}><Plus size={16} /></button></div>
          <div className="group-list-filters"><label className="ops-search"><Search size={14} /><input aria-label="Search groups" placeholder="Search groups" value={query} onChange={(event) => setQuery(event.target.value)} /></label><select aria-label="Filter groups by site" value={siteFilter} onChange={(event) => setSiteFilter(event.target.value)}><option value="all">All sites</option>{sites.map((site) => <option key={site}>{site}</option>)}</select></div>
          <div className="group-cards" role="list" aria-label="Camera groups">
            {visibleGroups.map((group) => {
              const groupCameras = cameras.filter((camera) => membership.get(camera.id)?.includes(group.id))
              const online = groupCameras.filter((camera) => camera.status === 'online').length
              return <article key={group.id} className={`group-card ${activeGroup?.id === group.id ? 'is-selected' : ''}`} role="listitem">
                <button className="group-card-main" onClick={() => { setActiveId(group.id); setCameraQuery(''); setError('') }} aria-pressed={activeGroup?.id === group.id}>
                  <span className={`group-color ${group.color}`}><Camera size={17} /></span><span className="group-card-copy"><b>{group.name}</b><small>{group.site || 'No site'}</small></span><ChevronRight size={15} className="group-card-chevron" />
                </button>
                <div className="group-card-meta"><span>{groupCameras.length} cameras</span><span className="group-card-online"><i />{online} online</span></div>
                <div className="group-card-progress"><i style={{ width: `${groupCameras.length ? online / groupCameras.length * 100 : 0}%` }} /></div>
              </article>
            })}
            {!visibleGroups.length && <div className="ops-empty"><Users size={22} /><b>No groups found</b><span>Try a different search or create a group.</span></div>}
          </div>
        </section>
        <section className="group-detail-panel" aria-label="Selected group details">
          {activeGroup ? <>
            <div className="group-detail-heading"><div><span className={`group-color large ${activeGroup.color}`}><Camera size={18} /></span><div>{renaming ? <form className="group-rename-form" onSubmit={(event) => { event.preventDefault(); saveRename() }}><input autoFocus aria-label="Group name" value={renameValue} maxLength={48} onChange={(event) => setRenameValue(event.target.value)} /><button aria-label="Save group name"><Check size={15} /></button><button type="button" aria-label="Cancel rename" onClick={() => setRenaming(false)}><X size={15} /></button></form> : <><h2>{activeGroup.name}</h2><p>{activeGroup.description}</p></>}</div></div><div className="group-detail-actions"><button className="ops-secondary" onClick={() => downloadGroupCsv(activeGroup.name, groupCameras)}><Download size={14} />Export CSV</button><button className="ops-icon-button danger" aria-label="Delete group" onClick={removeGroup}><Trash2 size={15} /></button></div></div>
            <div className="group-detail-site"><label htmlFor="group-site">Site</label><select id="group-site" value={activeGroup.site} onChange={(event) => updateGroup(activeGroup.id, { site: event.target.value })}>{!activeGroup.site && <option value="">No site</option>}{sites.map((site) => <option key={site}>{site}</option>)}</select><button className="ops-text-button" onClick={startRename}>Rename group</button></div>
            <div className="group-detail-stats"><div><b>{groupCameras.length}</b><span>assigned</span></div><div><b className="status-online-text">{groupCameras.filter((camera) => camera.status === 'online').length}</b><span>online</span></div><div><b className="status-degraded-text">{groupCameras.filter((camera) => camera.status === 'degraded').length}</b><span>degraded</span></div><div><b className="status-offline-text">{groupCameras.filter((camera) => camera.status === 'offline').length}</b><span>offline</span></div></div>
            <div className="group-camera-heading"><div><h3>Camera assignment</h3><p>Tick the cameras that belong to this group.</p></div><label className="ops-search compact-search"><Search size={13} /><input aria-label="Search cameras to assign" placeholder="Find camera" value={cameraQuery} onChange={(event) => setCameraQuery(event.target.value)} /></label></div>
            <div className="group-camera-list" role="group" aria-label={`Cameras assigned to ${activeGroup.name}`}>
              {availableCameras.map((camera) => {
                const ids = membership.get(camera.id) ?? []
                const checked = ids.includes(activeGroup.id)
                return <label className="group-camera-row" key={camera.id}><input type="checkbox" checked={checked} onChange={() => assignCamera(camera.id, checked ? ids.filter((id) => id !== activeGroup.id) : [...ids, activeGroup.id])} /><span className={`status-led ${camera.status}`} /><span className="group-camera-name"><b>{camera.name}</b><small>{camera.id}</small></span><span className="group-camera-status">{camera.status}</span></label>
              })}
              {!availableCameras.length && <div className="group-empty-cameras">{cameras.length ? 'No cameras match this search.' : 'No cameras registered yet.'}</div>}
            </div>
          </> : <div className="ops-empty detail-empty"><Users size={24} /><b>Select a camera group</b><span>Choose a group to view its site and camera assignments.</span></div>}
          {error && <p className="ops-form-error" role="alert">{error}</p>}
        </section>
      </div>
    </div>
    {showCreate && <div className="ops-modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setShowCreate(false) }}><section className="ops-modal" role="dialog" aria-modal="true" aria-labelledby="create-group-title"><header><div><span className="ops-eyebrow">ORGANIZE CAMERAS</span><h2 id="create-group-title">Create camera group</h2></div><button className="ops-icon-button" aria-label="Close dialog" onClick={() => setShowCreate(false)}><X size={16} /></button></header><form onSubmit={submitGroup}><label htmlFor="new-group-name">Group name</label><input id="new-group-name" value={draftName} onChange={(event) => setDraftName(event.target.value)} maxLength={48} placeholder="e.g. West loading dock" autoFocus /><label htmlFor="new-group-site">Site</label><select id="new-group-site" value={draftSite || sites[0] || ''} onChange={(event) => setDraftSite(event.target.value)}>{sites.map((site) => <option key={site}>{site}</option>)}</select><label htmlFor="new-group-description">Description <span>Optional</span></label><textarea id="new-group-description" value={draftDescription} onChange={(event) => setDraftDescription(event.target.value)} maxLength={120} placeholder="What does this group monitor?" />{error && <p className="ops-form-error" role="alert">{error}</p>}<footer><button type="button" className="ops-secondary" onClick={() => setShowCreate(false)}>Cancel</button><button className="ops-primary" disabled={!draftName.trim()}><Plus size={14} />Create group</button></footer></form></section></div>}
  </div>
}
