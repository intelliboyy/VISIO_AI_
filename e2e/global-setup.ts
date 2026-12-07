// Starts the real stack once for all tests: `python3 -m app.desktop` (free ports, MediaMTX, demo camera, exported UI)
// with a fresh data folder; waits for "VISIO_READY <url>"; stops it (and its children) afterwards.
import { spawn } from 'node:child_process'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'

export default async function globalSetup() {
  if (process.env.E2E_BASE_URL) return undefined                      // an already running instance
  const root = path.resolve(__dirname, '..')
  const data = mkdtempSync(path.join(tmpdir(), 'visio-e2e-'))
  const proc = spawn(process.env.PYTHON ?? 'python3', ['-m', 'app.desktop'], {
    cwd: path.join(root, 'backend'),
    env: { ...process.env, VMS_DATA_DIR: data, VMS_UI_DIR: path.join(root, 'out'), VMS_AUTOSELECT: process.env.VMS_AUTOSELECT ?? 'off' },
    stdio: ['ignore', 'pipe', 'inherit'],
  })
  const url = await new Promise<string>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('launcher did not report VISIO_READY within 180 s')), 180_000)
    proc.stdout!.on('data', (chunk: Buffer) => {
      const m = /VISIO_READY (\S+)/.exec(chunk.toString())
      if (m) { clearTimeout(timer); resolve(m[1]) }
    })
    proc.on('exit', (code) => { clearTimeout(timer); reject(new Error(`launcher exited with ${code}`)) })
  })
  process.env.E2E_BASE_URL = url
  process.env.E2E_DATA_DIR = data
  console.log(`e2e: Visio-IT VMS at ${url} (data ${data})`)
  return async () => {
    proc.kill('SIGTERM')
    await new Promise((r) => setTimeout(r, 1500))
  }
}
