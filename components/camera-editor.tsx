'use client'

import { useEffect, useMemo, useState } from 'react'
import { AlertTriangle, Check, Eye, EyeOff, LoaderCircle, RefreshCw, X } from 'lucide-react'
import type { Camera, SourceType } from '@/lib/mock/cameras'
import { cameraService, type CameraInput, type MediaFile, type RecentSources, type UrlPreview, type UsbDevice, type VendorPath } from '@/lib/services/cameras'
import { planVideoCameras, videoCameraName } from '@/lib/cameras/video-import'
import { useDialog } from '@/components/ui/use-dismiss'

export function suggestCameraId(cameras: Camera[]): string {
  const used = new Set(cameras.map((camera) => camera.id.toUpperCase()))
  let id = 1
  while (used.has(`CAM-${String(id).padStart(3, '0')}`)) id += 1
  return `CAM-${String(id).padStart(3, '0')}`
}

export interface CameraSavePayload { input: CameraInput; groupIds: string[] }

export interface RtspFields {
  sourceUri: string
  substream: string
  username: string
  password: string
  secure: boolean
  acceptSelfSigned: boolean
  recentId?: string
}

/** RTSP part of the save payload. With a Recent entry chosen, its id always goes along: the fields hold the masked
 *  link (maybe edited, e.g. another channel) and the server puts the stored login back only for the same camera. */
export function rtspSourceInput(fields: RtspFields): CameraInput {
  const secure = fields.secure || /^rtsps:/i.test(fields.sourceUri.trim())
  return {
    source_type: 'rtsp',
    ...(fields.recentId ? { recent_id: fields.recentId } : {}),
    source_uri: fields.sourceUri.trim(),
    sub_uri: fields.substream.trim() || null,
    ...(fields.username ? { username: fields.username, password: fields.password } : {}),
    ...(secure ? { accept_self_signed: fields.acceptSelfSigned } : {}),
  }
}

export function ago(iso: string, now = Date.now()): string {
  const minutes = Math.max(0, Math.round((now - new Date(iso).getTime()) / 60000))
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes} min ago`
  const hours = Math.round(minutes / 60)
  if (hours < 48) return `${hours} h ago`
  return `${Math.round(hours / 24)} days ago`
}

export default function CameraEditor({ camera, cameras, groups, selectedGroupIds = [], onSave, onBatchSave, onDelete, onClose }: {
  camera?: Camera
  cameras: Camera[]
  groups: { id: string; name: string }[]
  selectedGroupIds?: string[]
  onSave: (payload: CameraSavePayload) => Promise<void>
  onBatchSave?: (rows: CameraInput[]) => Promise<void>
  onDelete?: (camera: Camera) => void
  onClose: () => void
}) {
  const [sourceType, setSourceType] = useState<SourceType>(camera?.source_type ?? 'rtsp')
  const [id, setId] = useState(camera?.id ?? suggestCameraId(cameras))
  const [name, setName] = useState(camera?.name ?? '')
  const [selectedGroups, setSelectedGroups] = useState<string[]>(selectedGroupIds)
  const [area, setArea] = useState(camera?.area ?? '')
  // Editing: the masked URL (rtsp://user:****@host/...) is shown; sending it back unchanged keeps the stored password.
  const [sourceUri, setSourceUri] = useState(camera?.source_type === 'rtsp' ? camera.source_uri : '')
  const [substream, setSubstream] = useState(camera?.sub_uri ?? '')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [tags, setTags] = useState(camera?.tags.join(', ') ?? '')
  const [usbDevices, setUsbDevices] = useState<UsbDevice[] | null>(null)
  const [usbDevice, setUsbDevice] = useState(camera?.usb?.device ?? '')
  const [usbMode, setUsbMode] = useState(camera?.usb ? `${camera.usb.width}x${camera.usb.height}@${camera.usb.fps}` : '')
  const [mediaFiles, setMediaFiles] = useState<MediaFile[] | null>(null)
  const [filePath, setFilePath] = useState(camera?.file?.path ?? '')
  const [selectedFilePaths, setSelectedFilePaths] = useState<string[]>(camera?.file ? [camera.file.path] : [])
  const [loop, setLoop] = useState(camera?.file?.loop ?? true)
  const [recent, setRecent] = useState<RecentSources | null>(null)
  const [recentId, setRecentId] = useState('')
  const [preview, setPreview] = useState<UrlPreview | null>(null)
  const [acceptSelfSigned, setAcceptSelfSigned] = useState(camera?.accept_self_signed ?? false)
  const [vendors, setVendors] = useState<VendorPath[]>([])
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [lookupError, setLookupError] = useState('')
  useDialog(onClose)

  const loadUsb = () => { setLookupError(''); cameraService.usbDevices().then(setUsbDevices).catch((e: Error) => { setUsbDevices([]); setLookupError(e.message) }) }
  const loadFiles = () => { setLookupError(''); cameraService.mediaFiles().then(setMediaFiles).catch((e: Error) => { setMediaFiles([]); setLookupError(e.message) }) }
  useEffect(() => { if (sourceType === 'usb' && usbDevices === null) loadUsb(); if (sourceType === 'file' && mediaFiles === null) loadFiles() }, [sourceType]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (!camera) cameraService.recentSources().then(setRecent).catch(() => setRecent({ rtsp: [], usb: [] })) }, [camera])
  useEffect(() => { // live preview of what the server will connect to (same normaliser the backend saves with)
    if (sourceType !== 'rtsp' || !sourceUri.trim()) { setPreview(null); return }
    const timer = setTimeout(() => { cameraService.previewUrl(sourceUri.trim(), username, password).then(setPreview).catch(() => setPreview(null)) }, 300)
    return () => clearTimeout(timer)
  }, [sourceType, sourceUri, username, password])
  useEffect(() => { if (camera?.status_reason?.toLowerCase().includes('stream path')) cameraService.rtspHelp().then((help) => setVendors(help.vendors)).catch(() => undefined) }, [camera])
  useEffect(() => { // default to the first device / its best mode
    if (!usbDevices?.length) return
    const device = usbDevices.find((d) => d.device === usbDevice) ?? usbDevices[0]
    if (device.device !== usbDevice) setUsbDevice(device.device)
    const modes = device.formats.flatMap((f) => f.fps.map((fps) => `${f.w}x${f.h}@${fps}`))
    if (!modes.includes(usbMode)) setUsbMode(modes.find((m) => m.startsWith('1280x720@')) ?? modes[0] ?? '')
  }, [usbDevices, usbDevice]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!mediaFiles?.length) return
    if (!camera) {
      setSelectedFilePaths((current) => current.length ? current : [mediaFiles[0].path])
      return
    }
    if (!filePath) setFilePath(mediaFiles[0].path)
  }, [mediaFiles, filePath, camera])

  const usbOrdered = useMemo(() => {
    const order = new Map((recent?.usb ?? []).map((entry, index) => [entry.device, index]))
    return [...(usbDevices ?? [])].sort((a, b) => (order.get(a.device) ?? 99) - (order.get(b.device) ?? 99))
  }, [usbDevices, recent])
  const selectedUsb = usbDevices?.find((d) => d.device === usbDevice)
  const usbModes = useMemo(() => selectedUsb?.formats.flatMap((f) => f.fps.map((fps) => ({ key: `${f.w}x${f.h}@${fps}`, label: `${f.w} × ${f.h} · ${fps} FPS${f.pixel_formats.includes('mjpg') ? ' · MJPEG' : ''}` }))) ?? [], [selectedUsb])

  const idAvailable = camera?.id.toLowerCase() === id.trim().toLowerCase() || !cameras.some((item) => item.id.toLowerCase() === id.trim().toLowerCase())
  const validName = name.trim().length >= 2
  const validSource = sourceType === 'rtsp' ? (preview?.valid ?? /^(rtsps?:\/\/)?[^\s/]+/i.test(sourceUri.trim())) : sourceType === 'usb' ? Boolean(usbDevice && usbMode) : (camera ? Boolean(filePath) : selectedFilePaths.length > 0)
  const batchVideo = !camera && sourceType === 'file' && selectedFilePaths.length > 1 && Boolean(onBatchSave)
  const canSave = (batchVideo || validName) && id.trim().length > 0 && idAvailable && validSource && !saving
  const sourceHint = sourceType === 'rtsp' ? 'Paste the camera link (rtsp://host/path). The scheme and port are filled in for you.' : sourceType === 'usb' ? 'Choose a USB device detected on the server.' : 'Choose at least one video file from the server media folder.'

  const sourceInput = (): CameraInput => {
    if (sourceType === 'rtsp') {
      const chosen = !camera && recent?.rtsp.some((entry) => entry.id === recentId) ? recentId : undefined
      return rtspSourceInput({ sourceUri, substream, username, password, secure: Boolean(preview?.secure), acceptSelfSigned, recentId: chosen })
    }
    if (sourceType === 'usb') {
      const [size, fps] = usbMode.split('@')
      const [width, height] = size.split('x').map(Number)
      return { source_type: 'usb', usb: { device: usbDevice, width, height, fps: Number(fps) } }
    }
    return { source_type: 'file', file: { path: camera ? filePath : (selectedFilePaths[0] ?? filePath), loop } }
  }

  const toggleVideoFile = (path: string) => {
    setSelectedFilePaths((current) => current.includes(path) ? current.filter((item) => item !== path) : [...current, path])
  }

  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!canSave) return
    const idChanged = camera && camera.id !== id.trim()
    if (idChanged && !window.confirm('Changing the camera ID may affect linked sessions and events. Continue?')) return
    const groupNames = groups.filter((item) => selectedGroups.includes(item.id)).map((item) => item.name)
    const tagList = [...new Set(tags.split(',').map((tag) => tag.trim()).filter(Boolean))]
    setSaving(true)
    setError('')
    try {
      if (batchVideo && onBatchSave) {
        await onBatchSave(planVideoCameras(selectedFilePaths, {
          startId: id.trim(),
          existingIds: cameras.map((item) => item.id),
          group: groupNames[0] ?? '',
          area: area.trim(),
          tags: tagList,
          loop,
        }))
        return
      }
      const input: CameraInput = {
        ...(camera ? (idChanged ? { new_id: id.trim() } : {}) : { id: id.trim() }),
        name: name.trim(), area: area.trim(), group: groupNames[0] ?? '',
        tags: tagList,
        ...sourceInput(),
      }
      await onSave({ input, groupIds: selectedGroups })
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Saving failed')
    } finally {
      setSaving(false)
    }
  }

  const tilePreview = camera && camera.enabled !== false ? `${camera.stream.tile_snapshot_url}?_=${Date.now()}` : ''

  return <div className="camera-editor-backdrop" role="presentation" onClick={onClose}><section className="camera-editor" role="dialog" aria-modal="true" aria-labelledby="editor-title" onClick={(event) => event.stopPropagation()}>
    <header className="editor-head"><div><span className="editor-eyebrow">CAMERA MANAGEMENT</span><h2 id="editor-title">{camera ? 'Edit camera' : 'Add camera'}</h2></div><button className="camera-icon-button" aria-label="Close editor" onClick={onClose}><X /></button></header>
    <div className="editor-tabs" role="tablist" aria-label="Camera source type">{(['rtsp', 'usb', 'file'] as SourceType[]).map((type) => <button key={type} role="tab" aria-selected={sourceType === type} className={sourceType === type ? 'active' : ''} onClick={() => { setSourceType(type); setError('') }}>{type === 'rtsp' ? 'RTSP / IP' : type === 'usb' ? 'USB device' : 'Video file'}</button>)}</div>
    <form id="camera-form" onSubmit={submit}>
      <div className="editor-body"><div className="editor-form-grid">
        {batchVideo ? <div className="editor-wide video-batch-note"><b>One camera per file.</b><span>Names come from the filenames; the ID below is the first in a sequential series.</span></div> : <label>Camera name<input required autoFocus minLength={2} maxLength={60} value={name} onChange={(event) => setName(event.target.value)} placeholder="e.g. North entrance" /></label>}
        <label>{batchVideo ? 'First camera ID' : 'Camera ID'}<input required maxLength={32} value={id} onChange={(event) => setId(event.target.value.toUpperCase().replace(/[^A-Z0-9_-]/g, ''))} aria-invalid={!idAvailable} /><small>{idAvailable ? (batchVideo ? 'Following cameras increment automatically.' : 'Unique within this workspace.') : 'That ID is already in use.'}</small></label>
        <fieldset className="editor-wide editor-group-picker"><legend>Groups <span className="editor-optional">OPTIONAL · SELECT MULTIPLE</span></legend><div>{groups.map((item) => <label key={item.id}><input type="checkbox" checked={selectedGroups.includes(item.id)} onChange={() => setSelectedGroups((current) => current.includes(item.id) ? current.filter((gid) => gid !== item.id) : [...current, item.id])} />{item.name}</label>)}</div></fieldset>
        <label>Site / area <span className="editor-optional">OPTIONAL</span><input value={area} onChange={(event) => setArea(event.target.value)} maxLength={60} /></label>
        {sourceType === 'rtsp' && <>
          {!camera && (recent?.rtsp.length ?? 0) > 0 && <label className="editor-wide">Recent<select value={recentId} onChange={(event) => {
            const entry = recent?.rtsp.find((item) => item.id === event.target.value)
            setRecentId(event.target.value)
            if (entry) { setSourceUri(entry.source_uri ?? ''); setSubstream(entry.sub_uri ?? ''); setUsername(''); setPassword(''); if (!name.trim() && entry.camera_name) setName(entry.camera_name) }
          }}><option value="">Choose a recently used camera…</option>{recent?.rtsp.map((entry) => <option key={entry.id} value={entry.id}>{entry.label} · {ago(entry.last_connected_at)}</option>)}</select><small>The saved password stays on the server and is reused automatically.</small></label>}
          <label className="editor-wide">Stream URL<input value={sourceUri} onChange={(event) => { setSourceUri(event.target.value) }} placeholder="rtsp://192.168.1.50:554/stream1" autoCapitalize="off" spellCheck={false} /><small>{camera ? 'Leave the masked password (****) as is to keep the stored one.' : 'Credentials are stored only on the server and always masked in the UI.'}{preview?.valid && <><br />Will connect to <code>{preview.uri}</code></>}</small></label>
          {preview?.public_internet && <p className="editor-warning editor-wide"><AlertTriangle />This camera is reached over the public internet with plain RTSP: video and password travel unencrypted. Use an <b>rtsps://</b> link if the camera supports it, or connect through a VPN.</p>}
          {(preview?.secure || /^rtsps:/i.test(sourceUri)) && <label className="editor-checkbox editor-wide"><input type="checkbox" checked={acceptSelfSigned} onChange={(event) => setAcceptSelfSigned(event.target.checked)} /> Accept this camera&apos;s self-signed certificate <small>(the certificate is pinned on first connect; leave off if the camera has a valid one)</small></label>}
          <div className="editor-credential-grid"><label>Username<input value={username} onChange={(event) => { setUsername(event.target.value) }} autoComplete="off" placeholder={camera ? 'unchanged' : ''} /></label><label>Password<div className="editor-password"><input type={showPassword ? 'text' : 'password'} value={password} onChange={(event) => { setPassword(event.target.value) }} autoComplete="new-password" placeholder={camera ? 'unchanged' : ''} /><button type="button" aria-label={showPassword ? 'Hide password' : 'Show password'} onClick={() => setShowPassword((value) => !value)}>{showPassword ? <EyeOff /> : <Eye />}</button></div></label></div>
          <label className="editor-wide">Sub-stream URL <span className="editor-optional">RECOMMENDED</span><input value={substream} onChange={(event) => { setSubstream(event.target.value) }} placeholder="rtsp://192.168.1.50:554/stream2" autoCapitalize="off" spellCheck={false} /><small>Low-resolution H.264 stream used for wall tiles and snapshots; the main stream is then pulled only for the focus view.</small></label>
          <p className="editor-hint editor-wide">Transport is automatic: TCP first (works through NAT and port forwarding), UDP only if the camera needs it{camera?.transport === 'udp' ? ' — this camera uses UDP' : ''}.</p>
        </>}
        {sourceType === 'usb' && <div className="editor-notice editor-wide"><b>USB cameras must be plugged into the server running the backend.</b>{!camera && (recent?.usb.length ?? 0) > 0 && usbDevices && usbDevices.length > 0 && <label>Recent<select value="" onChange={(event) => {
            const entry = recent?.usb.find((item) => item.id === event.target.value)
            if (entry && usbDevices.some((d) => d.device === entry.device)) { setUsbDevice(entry.device); if (entry.mode) setUsbMode(`${entry.mode.width}x${entry.mode.height}@${entry.mode.fps}`) }
          }}><option value="">Choose a recently used device…</option>{recent?.usb.map((entry) => <option key={entry.id} value={entry.id}>{entry.device} · {entry.mode ? `${entry.mode.width}×${entry.mode.height} @ ${entry.mode.fps}` : ''} · {ago(entry.last_connected_at)}</option>)}</select></label>}<span>The device is opened only while someone is watching it, and encoded once to H.264.</span>
          {usbDevices === null ? <span><LoaderCircle className="spin" /> Looking for devices…</span> : usbDevices.length === 0 ? <span>No video capture devices found on the server. <button type="button" className="camera-secondary-button" onClick={loadUsb}><RefreshCw />Rescan</button></span> : <>
            <label>Detected device<select value={usbDevice} onChange={(event) => { setUsbDevice(event.target.value) }}>{usbOrdered.map((device) => <option key={device.device} value={device.device}>{device.name} · {device.device}</option>)}</select></label>
            <label>Capture format<select value={usbMode} onChange={(event) => { setUsbMode(event.target.value) }}>{usbModes.map((mode) => <option key={mode.key} value={mode.key}>{mode.label}</option>)}</select></label>
          </>}</div>}
        {sourceType === 'file' && <div className="editor-notice editor-wide"><b>File-simulated cameras loop a video as if it were a live camera.</b><span>Put .mp4/.mkv/.mov files in <code>backend/media/</code> on the server.</span>
          {mediaFiles === null ? <span><LoaderCircle className="spin" /> Loading files…</span> : mediaFiles.length === 0 ? <span>No video files found. <button type="button" className="camera-secondary-button" onClick={loadFiles}><RefreshCw />Rescan</button></span> : <>
            {camera ? <label>Video file<select value={filePath} onChange={(event) => { setFilePath(event.target.value) }}>{mediaFiles.map((file) => <option key={file.path} value={file.path}>{file.path} · {file.size_mb} MB</option>)}</select></label> : <>
              <div className="video-file-picker">
                <div className="video-file-picker-head"><b>Video files <span className="editor-optional">SELECT ONE OR MORE · EACH BECOMES A CAMERA</span></b><button type="button" className="camera-secondary-button" onClick={() => setSelectedFilePaths(selectedFilePaths.length === mediaFiles.length ? [] : mediaFiles.map((file) => file.path))}>{selectedFilePaths.length === mediaFiles.length ? 'Clear all' : 'Select all'}</button></div>
                <div className="video-file-list">{mediaFiles.map((file) => <label key={file.path} className={`video-file-option${selectedFilePaths.includes(file.path) ? ' selected' : ''}`}><input type="checkbox" checked={selectedFilePaths.includes(file.path)} onChange={() => toggleVideoFile(file.path)} /><span className="video-file-name">{videoCameraName(file.path)}</span><span className="video-file-meta">{file.size_mb} MB</span></label>)}</div>
              </div>
              <p className="editor-hint">{selectedFilePaths.length === 0 ? 'Select at least one video file.' : selectedFilePaths.length === 1 ? `One camera: ${videoCameraName(selectedFilePaths[0])} · ID ${id}.` : `${selectedFilePaths.length} cameras · names from filenames, IDs from ${id}.`}</p>
            </>}
            <label className="editor-checkbox"><input type="checkbox" checked={loop} onChange={(event) => setLoop(event.target.checked)} /> Loop video</label>
          </>}</div>}
        <label className="editor-wide">Tags<input value={tags} onChange={(event) => setTags(event.target.value)} placeholder="perimeter, safety" /><small>Separate tags with commas.</small></label>
      </div>
      {lookupError && <p className="editor-error">{lookupError}</p>}
      {camera && camera.status !== 'online' && camera.status_reason && <div className="editor-warning" role="status"><AlertTriangle /><span><b>{camera.status === 'connecting' ? 'Connecting' : 'Not connected'}:</b> {camera.status_reason}{vendors.length > 0 && <>
        <br />Typical stream paths: {vendors.map((v) => `${v.vendor} ${v.main}${v.sub ? ` (sub ${v.sub})` : ''}`).join(' · ')}</>}</span></div>}
      {camera?.transcoding_note && <p className="editor-warning"><AlertTriangle />{camera.transcoding_note}: browsers cannot play this codec, so the wall shows a converted H.264 copy (uses some CPU while watched).</p>}
      {!idAvailable && <p className="editor-error">A camera with this ID already exists.</p>}
      {!validSource && <p className="editor-error">{sourceHint}</p>}
      {error && <p className="editor-error" role="alert">{error}</p>}
      <div className="editor-preview"><span className="editor-preview-label">PREVIEW</span><div className="editor-preview-screen">{tilePreview ? <img src={tilePreview} alt={`Current frame from ${camera?.name}`} style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'contain' }} /> : null}<span className="preview-live"><i />{camera ? camera.status.toUpperCase() : 'NEW'}</span>{!tilePreview && <span>{camera?.name ?? (name || 'Camera preview')}</span>}<small>{camera?.id ?? id}</small></div></div>
      </div>
      <footer className="editor-footer">{camera && onDelete && <button type="button" className="camera-danger-button" onClick={() => onDelete(camera)}>Delete camera</button>}<div /><button type="button" className="camera-secondary-button" onClick={onClose}>Cancel</button><button type="submit" className="camera-primary-button" disabled={!canSave}>{saving ? <LoaderCircle className="spin" /> : <Check />}{camera ? 'Save changes' : batchVideo ? `Add ${selectedFilePaths.length} cameras` : 'Add camera'}</button></footer>
    </form>
  </section></div>
}
