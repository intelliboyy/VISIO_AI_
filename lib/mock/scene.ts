import type { Camera } from './cameras'

type DrawItem = { canvas: HTMLCanvasElement; camera: Camera; fps: number; lastDraw: number }
const drawings = new Map<HTMLCanvasElement, DrawItem>()
let frameRequest = 0

function drawScene(item: DrawItem, now: number): void {
  const { canvas, camera } = item
  const context = canvas.getContext('2d')
  if (!context) return
  const width = canvas.width
  const height = canvas.height
  const t = now / 1000
  const palette: Record<Camera['scene'], { sky: string; ground: string; accent: string }> = {
    gate: { sky: '#263b43', ground: '#303a3a', accent: '#d7aa5a' },
    warehouse: { sky: '#28343a', ground: '#293237', accent: '#6aa8a0' },
    yard: { sky: '#22343a', ground: '#34393a', accent: '#92a16d' },
    corridor: { sky: '#273238', ground: '#252e32', accent: '#c1a767' },
    weighbridge: { sky: '#314046', ground: '#363b3b', accent: '#c59656' },
    boiler: { sky: '#343b3c', ground: '#292e30', accent: '#bb8058' },
    loading: { sky: '#26383f', ground: '#31383a', accent: '#d0a661' },
  }
  const colors = palette[camera.scene]
  const horizon = height * 0.43
  const gradient = context.createLinearGradient(0, 0, 0, height)
  gradient.addColorStop(0, colors.sky)
  gradient.addColorStop(horizon / height, '#465052')
  gradient.addColorStop(horizon / height + 0.01, colors.ground)
  gradient.addColorStop(1, '#171c1f')
  context.fillStyle = gradient
  context.fillRect(0, 0, width, height)

  context.strokeStyle = 'rgba(211,222,212,.11)'
  context.lineWidth = Math.max(1, width / 850)
  for (let i = -5; i <= 5; i += 1) {
    context.beginPath()
    context.moveTo(width / 2 + i * width * 0.025, horizon)
    context.lineTo(width / 2 + i * width * 0.13, height)
    context.stroke()
  }
  for (let i = 1; i < 7; i += 1) {
    const y = horizon + ((height - horizon) * i * i) / 49
    context.beginPath()
    context.moveTo(0, y)
    context.lineTo(width, y)
    context.stroke()
  }
  context.fillStyle = '#4c5857'
  context.fillRect(width * 0.07, horizon * 0.38, width * 0.24, horizon * 0.62)
  context.fillRect(width * 0.72, horizon * 0.25, width * 0.18, horizon * 0.75)
  context.fillStyle = colors.accent
  context.globalAlpha = 0.5
  context.fillRect(width * 0.08, horizon * 0.42, width * 0.22, height * 0.025)
  context.globalAlpha = 1

  if (camera.status !== 'offline') {
    const x = width * (0.5 + Math.sin(t * 0.22 + Number(camera.id.slice(-3))) * 0.12)
    const y = height * 0.68
    const scale = width / 500
    context.fillStyle = 'rgba(12,18,18,.85)'
    context.beginPath()
    context.ellipse(x, y + 12 * scale, 10 * scale, 3 * scale, 0, 0, Math.PI * 2)
    context.fill()
    context.fillStyle = '#20292b'
    context.fillRect(x - 4 * scale, y - 1 * scale, 8 * scale, 12 * scale)
    context.beginPath()
    context.arc(x, y - 5 * scale, 4 * scale, 0, Math.PI * 2)
    context.fill()
    context.strokeStyle = '#d87455'
    context.lineWidth = Math.max(1, scale)
    context.strokeRect(x - 12 * scale, y - 12 * scale, 24 * scale, 28 * scale)
    context.fillStyle = '#ffcf99'
    context.font = `bold ${Math.max(9, width * 0.022)}px monospace`
    context.fillText('PERSON · 94%', x - 12 * scale, y - 17 * scale)
  }

  const vignette = context.createRadialGradient(width / 2, height / 2, height * 0.2, width / 2, height / 2, width * 0.75)
  vignette.addColorStop(0, 'rgba(0,0,0,0)')
  vignette.addColorStop(1, 'rgba(0,0,0,.42)')
  context.fillStyle = vignette
  context.fillRect(0, 0, width, height)
  context.fillStyle = 'rgba(255,255,255,.72)'
  context.font = `bold ${Math.max(9, width * 0.02)}px monospace`
  context.fillText(camera.id, width * 0.035, height * 0.93)
  context.fillStyle = '#f04e5e'
  context.beginPath()
  context.arc(width * 0.94, height * 0.055, Math.max(3, width * 0.006), 0, Math.PI * 2)
  context.fill()
  context.fillStyle = 'rgba(255,255,255,.75)'
  context.font = `${Math.max(8, width * 0.016)}px monospace`
  context.fillText('REC', width * 0.86, height * 0.06)
}

function tick(now: number): void {
  for (const item of drawings.values()) {
    if (now - item.lastDraw >= 1000 / item.fps) {
      item.lastDraw = now
      drawScene(item, now)
    }
  }
  if (drawings.size > 0) frameRequest = window.requestAnimationFrame(tick)
  else frameRequest = 0
}

export function attachMockScene(canvas: HTMLCanvasElement, camera: Camera, fps: number): () => void {
  const dpr = Math.min(window.devicePixelRatio || 1, 2)
  const bounds = canvas.getBoundingClientRect()
  canvas.width = Math.max(1, Math.round(bounds.width * dpr))
  canvas.height = Math.max(1, Math.round(bounds.height * dpr))
  const item: DrawItem = { canvas, camera, fps, lastDraw: 0 }
  drawings.set(canvas, item)
  if (!frameRequest) frameRequest = window.requestAnimationFrame(tick)
  const resizeObserver = new ResizeObserver(() => {
    const rect = canvas.getBoundingClientRect()
    const ratio = Math.min(window.devicePixelRatio || 1, 2)
    canvas.width = Math.max(1, Math.round(rect.width * ratio))
    canvas.height = Math.max(1, Math.round(rect.height * ratio))
  })
  resizeObserver.observe(canvas)
  return () => {
    resizeObserver.disconnect()
    drawings.delete(canvas)
    if (drawings.size === 0 && frameRequest) {
      window.cancelAnimationFrame(frameRequest)
      frameRequest = 0
    }
  }
}
