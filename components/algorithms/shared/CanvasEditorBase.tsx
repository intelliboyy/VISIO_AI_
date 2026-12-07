'use client'

import { Grid2X2, Hand, MousePointer2, Redo2, Ruler, Undo2, ZoomIn, ZoomOut } from 'lucide-react'
import { useCallback, useRef, useState, type KeyboardEvent, type PointerEvent, type WheelEvent } from 'react'
import { CameraPlayer } from '@/components/video/CameraPlayer'
import { elementToNormalized, getContainedFrameRect, normalizedToElement, type FrameRect } from '@/lib/geometry/frameTransform'
import type { Camera } from '@/lib/mock/cameras'
import { hasSelfIntersection, type NormalizedPoint } from '@/lib/geometry/polygon'
import './CanvasEditorBase.css'

type GeometryTool = 'polygon' | 'line' | 'radius'
interface CanvasEditorBaseProps {
  camera: Camera
  points: NormalizedPoint[]
  onPointsChange: (points: NormalizedPoint[]) => void
  shape: GeometryTool
  color?: string
  onComplete?: () => void
  /** Frozen frame to draw on (spec: editors use one snapshot). Avoids a refreshing player while drawing. */
  backgroundUrl?: string
}

export function CanvasEditorBase({ camera, points, onPointsChange, shape, color = '#f4b95f', onComplete, backgroundUrl }: CanvasEditorBaseProps) {
  const svgRef = useRef<SVGSVGElement>(null)
  const historyRef = useRef<NormalizedPoint[][]>([])
  const redoRef = useRef<NormalizedPoint[][]>([])
  const spacePressed = useRef(false)
  const panStart = useRef<{ x: number; y: number; center: NormalizedPoint } | null>(null)
  const [selected, setSelected] = useState<number | null>(null)
  const [dragging, setDragging] = useState<number | null>(null)
  const [grid, setGrid] = useState(true)
  const [snap, setSnap] = useState(true)
  const [zoom, setZoom] = useState(1)
  const [center, setCenter] = useState<NormalizedPoint>({ x: 0.5, y: 0.5 })
  const [tool, setTool] = useState<'draw' | 'select'>('draw')
  const frame = camera.resolution ?? { w: 1920, h: 1080 }
  const vbWidth = frame.w / zoom
  const vbHeight = frame.h / zoom
  const viewBox = `${frame.w * center.x - vbWidth / 2} ${frame.h * center.y - vbHeight / 2} ${vbWidth} ${vbHeight}`

  const pointFromPointer = useCallback((event: { clientX: number; clientY: number }): NormalizedPoint | null => {
    const svg = svgRef.current
    if (!svg) return null
    const bounds = svg.getBoundingClientRect()
    const drawnRect: FrameRect = getContainedFrameRect({ x: 0, y: 0, width: bounds.width, height: bounds.height }, { width: vbWidth, height: vbHeight })
    const screenPoint = elementToNormalized({ x: event.clientX - bounds.left, y: event.clientY - bounds.top }, drawnRect)
    if (!screenPoint) return null
    let x = center.x - 0.5 / zoom + screenPoint.x / zoom
    let y = center.y - 0.5 / zoom + screenPoint.y / zoom
    if (snap) {
      const edgeX = Math.min(1, 6 / frame.w)
      const edgeY = Math.min(1, 6 / frame.h)
      if (x < edgeX) x = 0
      if (x > 1 - edgeX) x = 1
      if (y < edgeY) y = 0
      if (y > 1 - edgeY) y = 1
    }
    if (x < 0 || x > 1 || y < 0 || y > 1) return null
    return { x, y }
  }, [center, frame.h, frame.w, snap, vbHeight, vbWidth, zoom])

  const push = useCallback((next: NormalizedPoint[]) => {
    historyRef.current = [...historyRef.current.slice(-39), points]
    redoRef.current = []
    onPointsChange(next)
  }, [onPointsChange, points])

  const undo = useCallback(() => {
    const previous = historyRef.current.pop()
    if (!previous) return
    redoRef.current = [...redoRef.current, points]
    onPointsChange(previous)
    setSelected(null)
  }, [onPointsChange, points])

  const redo = useCallback(() => {
    const next = redoRef.current.pop()
    if (!next) return
    historyRef.current = [...historyRef.current, points]
    onPointsChange(next)
  }, [onPointsChange, points])

  const onKeyDown = (event: KeyboardEvent<SVGSVGElement>) => {
    if (event.code === 'Space') { spacePressed.current = true; event.preventDefault(); return }
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'z') { event.preventDefault(); event.shiftKey ? redo() : undo(); return }
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'y') { event.preventDefault(); redo(); return }
    if (event.key === 'Escape') { push([]); setSelected(null); return }
    if (event.key === 'Enter' && (shape !== 'polygon' || points.length >= 3)) { onComplete?.(); return }
    if (event.key === 'Delete' || event.key === 'Backspace') {
      if (selected !== null) push(points.filter((_, index) => index !== selected))
      else push([])
      setSelected(null)
      return
    }
    if (selected !== null && ['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(event.key)) {
      event.preventDefault()
      const step = (event.shiftKey ? 10 : 1) / Math.max(frame.w, frame.h)
      const next = points.map((point, index) => index !== selected ? point : {
        x: Math.min(1, Math.max(0, point.x + (event.key === 'ArrowLeft' ? -step : event.key === 'ArrowRight' ? step : 0))),
        y: Math.min(1, Math.max(0, point.y + (event.key === 'ArrowUp' ? -step : event.key === 'ArrowDown' ? step : 0))),
      })
      push(next)
    }
  }

  const handlePointerDown = (event: PointerEvent<SVGSVGElement>) => {
    if (event.button === 2) { event.preventDefault(); push([]); return }
    if (spacePressed.current) {
      panStart.current = { x: event.clientX, y: event.clientY, center }
      event.currentTarget.setPointerCapture(event.pointerId)
      return
    }
    if (event.target instanceof SVGSVGElement && tool === 'select') setSelected(null)
    if (event.target instanceof SVGSVGElement && tool === 'draw') {
      const point = pointFromPointer(event)
      if (!point) return
      const next = shape === 'radius' || (shape === 'line' && points.length >= 2) ? [point] : [...points, point]
      push(next)
      setSelected(next.length - 1)
    }
  }

  const handlePointerMove = (event: PointerEvent<SVGSVGElement>) => {
    if (panStart.current) {
      const bounds = event.currentTarget.getBoundingClientRect()
      const start = panStart.current
      setCenter({
        x: Math.min(1, Math.max(0, start.center.x - (event.clientX - start.x) / bounds.width / zoom)),
        y: Math.min(1, Math.max(0, start.center.y - (event.clientY - start.y) / bounds.height / zoom)),
      })
      return
    }
    if (dragging !== null) {
      const point = pointFromPointer(event)
      if (point) onPointsChange(points.map((current, index) => index === dragging ? point : current))
    }
  }

  const startVertexDrag = (index: number, event: PointerEvent<SVGCircleElement>) => {
    event.stopPropagation()
    event.currentTarget.ownerSVGElement?.focus()
    historyRef.current = [...historyRef.current.slice(-39), points]
    redoRef.current = []
    setSelected(index)
    setDragging(index)
    event.currentTarget.ownerSVGElement?.setPointerCapture(event.pointerId)
  }

  const screenPoints = points.map((point) => normalizedToElement({ x: point.x, y: point.y }, { x: 0, y: 0, width: frame.w, height: frame.h }))
  const geometry = screenPoints.map((point) => `${point.x},${point.y}`).join(' ')
  const invalidPolygon = shape === 'polygon' && hasSelfIntersection(points)
  const onWheel = (event: WheelEvent<SVGSVGElement>) => {
    event.preventDefault()
    setZoom((value) => Math.min(4, Math.max(1, value + (event.deltaY < 0 ? 0.2 : -0.2))))
  }

  return <section className="canvas-editor" aria-label={`Spatial editor for ${camera.name}`}>
    <div className="canvas-toolbar">
      <div className="canvas-tool-group" role="group" aria-label="Editor tools">
        <button type="button" aria-pressed={tool === 'select'} onClick={() => setTool('select')}><MousePointer2 /> Select</button>
        <button type="button" aria-pressed={tool === 'draw'} onClick={() => setTool('draw')}><Ruler /> Draw</button>
        <button type="button" aria-pressed={grid} onClick={() => setGrid((value) => !value)}><Grid2X2 /> Grid</button>
        <button type="button" aria-pressed={snap} onClick={() => setSnap((value) => !value)}><span className="snap-icon">⌗</span> Snap</button>
      </div>
      <div className="canvas-tool-group" role="group" aria-label="Canvas zoom and history">
        <button type="button" aria-label="Undo" onClick={undo} disabled={!historyRef.current.length}><Undo2 /></button>
        <button type="button" aria-label="Redo" onClick={redo} disabled={!redoRef.current.length}><Redo2 /></button>
        <button type="button" aria-label="Zoom out" onClick={() => setZoom((value) => Math.max(1, value - 0.25))}><ZoomOut /></button>
        <span className="canvas-zoom">{Math.round(zoom * 100)}%</span>
        <button type="button" aria-label="Zoom in" onClick={() => setZoom((value) => Math.min(4, value + 0.25))}><ZoomIn /></button>
        <button type="button" aria-label="Fit canvas" onClick={() => { setZoom(1); setCenter({ x: 0.5, y: 0.5 }) }}><Hand /></button>
      </div>
    </div>
    <div className="canvas-frame" style={{ aspectRatio: `${frame.w} / ${frame.h}` }}>
      {backgroundUrl
        ? <img src={backgroundUrl} alt={`Frozen frame from ${camera.name}`} draggable={false} style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'contain', background: '#070a0e' }} />
        : <CameraPlayer camera={camera} quality="focus" mode="snapshot" />}
      <svg
        ref={svgRef}
        data-keeps-escape={points.length ? '' : undefined}
        className={`canvas-overlay${grid ? ' with-grid' : ''}`}
        viewBox={viewBox}
        preserveAspectRatio="xMidYMid meet"
        role="img"
        aria-label={shape === 'line' ? 'Click twice to draw a counting line' : shape === 'radius' ? 'Click to place a proximity threshold' : 'Click to draw a polygon; press Enter to finish'}
        tabIndex={0}
        onKeyDown={onKeyDown}
        onKeyUp={(event) => { if (event.code === 'Space') spacePressed.current = false }}
        onBlur={() => { spacePressed.current = false }}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={(event) => { setDragging(null); panStart.current = null; if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId) }}
        onContextMenu={(event) => event.preventDefault()}
        onWheel={onWheel}
        onDoubleClick={(event) => { event.preventDefault(); if (shape === 'polygon' && points.length >= 3) onComplete?.() }}
      >
        <defs>
          <pattern id="canvas-grid" width={frame.w / 20} height={frame.h / 12} patternUnits="userSpaceOnUse"><path d={`M ${frame.w / 20} 0 L 0 0 0 ${frame.h / 12}`} fill="none" stroke="rgba(255,255,255,.15)" strokeWidth={Math.max(frame.w / 1000, 1)} /></pattern>
        </defs>
        {grid && <rect x="0" y="0" width={frame.w} height={frame.h} fill="url(#canvas-grid)" pointerEvents="none" />}
        {shape === 'polygon' && screenPoints.length >= 3 && <polygon points={geometry} fill={`${invalidPolygon ? '#ef6b5c' : color}22`} stroke={invalidPolygon ? '#ef6b5c' : color} strokeDasharray={invalidPolygon ? '12 8' : undefined} strokeWidth={Math.max(frame.w / 280, 2)} strokeLinejoin="round" />}
        {shape === 'line' && screenPoints.length >= 2 && <><line x1={screenPoints[0].x} y1={screenPoints[0].y} x2={screenPoints[1].x} y2={screenPoints[1].y} stroke={color} strokeWidth={Math.max(frame.w / 220, 4)} /><path d={`M ${screenPoints[1].x - 12} ${screenPoints[1].y - 8} L ${screenPoints[1].x} ${screenPoints[1].y} L ${screenPoints[1].x - 12} ${screenPoints[1].y + 8}`} fill="none" stroke={color} strokeWidth={Math.max(frame.w / 260, 3)} /></>}
        {shape === 'radius' && screenPoints.length > 0 && <><circle cx={screenPoints[0].x} cy={screenPoints[0].y} r={frame.w * 0.3} fill="#e9af5722" stroke="#e9af57" strokeDasharray="12 8" strokeWidth={Math.max(frame.w / 350, 2)} /><circle cx={screenPoints[0].x} cy={screenPoints[0].y} r={frame.w * 0.12} fill="#ef6b5c22" stroke="#ef6b5c" strokeWidth={Math.max(frame.w / 350, 2)} /></>}
        {shape !== 'radius' && screenPoints.length > 1 && points.length < 3 && <polyline points={geometry} fill="none" stroke={color} strokeWidth={Math.max(frame.w / 280, 2)} strokeDasharray="12 8" />}
        {screenPoints.map((point, index) => <circle key={`${index}-${points.length}`} cx={point.x} cy={point.y} r={frame.w / 90 / zoom} fill="white" stroke={color} strokeWidth={frame.w / 450 / zoom} className={selected === index ? 'canvas-handle selected' : 'canvas-handle'} onPointerDown={(event) => startVertexDrag(index, event)} />)}
      </svg>
      <div className="canvas-frame-label"><span>{camera.id}</span><span>{frame.w} × {frame.h}</span></div>
    </div>
    <div className="canvas-hint"><span>{shape === 'line' ? 'Click two points to set line direction' : shape === 'radius' ? 'Click to place the forklift reference point' : 'Click to add vertices · Double-click or Enter to finish'}</span><span>Space + drag to pan · Scroll to zoom · Esc to cancel</span></div>
  </section>
}
