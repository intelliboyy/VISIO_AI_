export interface Size { width: number; height: number }
export interface Point { x: number; y: number }
export interface FrameRect extends Point, Size {}

export function getContainedFrameRect(container: FrameRect, frame: Size): FrameRect {
  if (container.width <= 0 || container.height <= 0 || frame.width <= 0 || frame.height <= 0) {
    return { x: container.x, y: container.y, width: 0, height: 0 }
  }
  const scale = Math.min(container.width / frame.width, container.height / frame.height)
  const width = frame.width * scale
  const height = frame.height * scale
  return { x: container.x + (container.width - width) / 2, y: container.y + (container.height - height) / 2, width, height }
}

export function normalizedToElement(point: Point, drawnRect: FrameRect): Point {
  return { x: drawnRect.x + point.x * drawnRect.width, y: drawnRect.y + point.y * drawnRect.height }
}

export function elementToNormalized(point: Point, drawnRect: FrameRect): Point | null {
  if (drawnRect.width <= 0 || drawnRect.height <= 0 || point.x < drawnRect.x || point.y < drawnRect.y || point.x > drawnRect.x + drawnRect.width || point.y > drawnRect.y + drawnRect.height) return null
  return { x: (point.x - drawnRect.x) / drawnRect.width, y: (point.y - drawnRect.y) / drawnRect.height }
}

export function normalizedToDevicePixels(point: Point, drawnRect: FrameRect, devicePixelRatio: number): Point {
  const elementPoint = normalizedToElement(point, drawnRect)
  return { x: elementPoint.x * devicePixelRatio, y: elementPoint.y * devicePixelRatio }
}

export function devicePixelsToNormalized(point: Point, drawnRect: FrameRect, devicePixelRatio: number): Point | null {
  if (devicePixelRatio <= 0) return null
  return elementToNormalized({ x: point.x / devicePixelRatio, y: point.y / devicePixelRatio }, drawnRect)
}
