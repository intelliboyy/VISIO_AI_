export type CameraStatus = 'online' | 'degraded' | 'offline' | 'connecting'
export type SourceType = 'rtsp' | 'usb' | 'file'
export type SceneName = 'gate' | 'warehouse' | 'yard' | 'corridor' | 'weighbridge' | 'boiler' | 'loading'

export interface Camera {
  id: string
  name: string
  area: string
  group: string
  source_type: SourceType
  source_uri: string
  tags: string[]
  status: CameraStatus
  resolution: { w: number; h: number } | null
  fps: number | null
  codec: string | null
  has_substream: boolean
  scene: SceneName
  stream: { whep_url_main: string | null; whep_url_sub: string | null; snapshot_url: string; tile_snapshot_url: string }
  analytics: { algorithm: string | null; mode: 'none' | 'headless' | 'displayed'; session_id?: string | null }
  last_seen: string | null
  created_at: string
  loop?: boolean
  // Present for cameras served by the backend (real mode)
  sub_uri?: string | null
  usb?: { device: string; width: number; height: number; fps: number } | null
  file?: { path: string; loop: boolean } | null
  enabled?: boolean
  status_reason?: string | null
  transcoding_note?: string | null
  transport?: 'tcp' | 'udp' | null
  accept_self_signed?: boolean
}

/** Mock data is used only when NEXT_PUBLIC_USE_MOCK is not "false". */
export const USE_MOCK = process.env.NEXT_PUBLIC_USE_MOCK !== 'false'

const names = [
  ['Gate A', 'Entry Lane 1', 'gate'], ['Weighbridge 2', 'Approach', 'weighbridge'],
  ['Warehouse 1', 'Aisle 4', 'warehouse'], ['Loading Bay', 'Dock 03', 'loading'],
  ['Perimeter North', 'Fence 2', 'yard'], ['Boiler Room', 'West', 'boiler'],
  ['Control Room', 'Overview', 'corridor'], ['Warehouse 2', 'Packing', 'warehouse'],
  ['Gate B', 'Exit Lane', 'gate'], ['Yard', 'South Access', 'yard'],
  ['Loading Bay', 'Dock 01', 'loading'], ['Weighbridge 1', 'Scale', 'weighbridge'],
] as const
const groups = ['Gate A', 'Weighbridge', 'Warehouse 1', 'Warehouse 2', 'Loading Bay', 'Boiler Room', 'Perimeter North', 'Control Room']

export const mockCameras: Camera[] = Array.from({ length: 100 }, (_, index): Camera => {
  const number = index + 1
  const [place, detail, scene] = names[index % names.length]
  const status: CameraStatus = number % 17 === 0 ? 'offline' : number % 11 === 0 ? 'degraded' : 'online'
  const source_type: SourceType = number <= 70 ? 'rtsp' : number <= 90 ? 'usb' : 'file'
  return {
    id: `CAM-${String(number).padStart(3, '0')}`,
    name: `${place} · ${detail}`,
    area: ['North Campus', 'Production Hall', 'East Yard'][index % 3],
    group: groups[index % groups.length],
    source_type,
    source_uri: source_type === 'rtsp' ? `rtsp://operator:••••••@10.20.${Math.floor(index / 50)}.${20 + index}:554/stream1` : source_type === 'usb' ? `USB Camera ${index - 69}` : `file://samples/${scene}-${index % 6 + 1}.mp4`,
    tags: index % 3 === 0 ? ['perimeter', 'analytics'] : index % 3 === 1 ? ['production'] : ['safety'],
    status,
    resolution: status === 'offline' ? null : { w: 1920, h: 1080 },
    fps: status === 'offline' ? null : status === 'degraded' ? 12 : 24,
    codec: status === 'offline' ? null : 'H.264',
    has_substream: number % 7 !== 0,
    scene,
    stream: { whep_url_main: null, whep_url_sub: null, snapshot_url: '', tile_snapshot_url: '' },
    analytics: number % 9 === 0 ? { algorithm: 'Intrusion', mode: number % 18 === 0 ? 'displayed' : 'headless' } : { algorithm: null, mode: 'none' },
    last_seen: status === 'offline' ? new Date(Date.now() - number * 60_000).toISOString() : null,
    created_at: new Date(Date.now() - number * 86_400_000).toISOString(),
    loop: source_type === 'file',
  }
})

export function getCamera(id: string): Camera | undefined {
  return mockCameras.find((camera) => camera.id === id)
}
