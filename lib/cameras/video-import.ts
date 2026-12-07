import type { CameraInput } from '@/lib/services/cameras'

/** Human-readable camera name for a video file: file stem, separators turned into spaces. */
export function videoCameraName(filePath: string): string {
  const base = filePath.split(/[\\/]/).pop() ?? filePath
  const stem = base.replace(/\.[^.]+$/, '')
  return stem.replace(/[_-]+/g, ' ').replace(/\s+/g, ' ').trim() || 'Video camera'
}

function allocateId(startId: string, used: Set<string>): string {
  const numbered = startId.match(/^(.*?)(\d+)$/)
  let candidate = startId
  let step = 1
  while (used.has(candidate.toUpperCase())) {
    step += 1
    candidate = numbered
      ? `${numbered[1]}${String(Number(numbered[2]) + step - 1).padStart(numbered[2].length, '0')}`
      : `${startId}-${step}`
  }
  used.add(candidate.toUpperCase())
  return candidate
}

export interface VideoBatchOptions {
  startId: string
  existingIds: string[]
  group?: string
  area?: string
  tags?: string[]
  loop?: boolean
}

/**
 * Turn a set of server video files into independent file-backed cameras.
 * IDs start at the requested ID and skip anything already registered; names come
 * from each file so every camera is identifiable without extra typing.
 */
export function planVideoCameras(paths: string[], options: VideoBatchOptions): CameraInput[] {
  const usedIds = new Set(options.existingIds.map((id) => id.toUpperCase()))
  const usedNames = new Set<string>()
  return [...new Set(paths.map((path) => path.trim()).filter(Boolean))].map((path) => {
    const stem = videoCameraName(path)
    let name = stem
    let suffix = 2
    while (usedNames.has(name.toLowerCase())) name = `${stem} (${suffix++})`
    usedNames.add(name.toLowerCase())
    return {
      id: allocateId(options.startId, usedIds),
      name,
      source_type: 'file',
      file: { path, loop: options.loop ?? true },
      ...(options.group ? { group: options.group } : {}),
      ...(options.area ? { area: options.area } : {}),
      ...(options.tags?.length ? { tags: options.tags } : {}),
    }
  })
}
