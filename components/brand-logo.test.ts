import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { BrandLogo } from './brand-logo'
import { describe, expect, it } from 'vitest'

const MARK = ['<i />', '<i />', '<i />', '<i />'].join('')   // the old 4-square brand mark
const root = process.cwd()
const walk = (dir: string): string[] => readdirSync(dir).flatMap((n) => {
  const p = join(dir, n)
  return statSync(p).isDirectory() ? walk(p) : [p]
})
const PNG = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])
const isPng = (p: string) => existsSync(p) && readFileSync(p).subarray(0, 8).equals(PNG)

describe('brand logo', () => {
  it('no component still draws the 4-square CSS mark', () => {
    const offenders = walk(join(root, 'components')).filter((f) => f.endsWith('.tsx') && readFileSync(f, 'utf8').includes(MARK))
    expect(offenders).toEqual([])
  })
  // pages share the app shell's top bar; the live wall adds the mark back in kiosk mode, where the shell is hidden
  it.each(['shell/topbar', 'live-wall', 'auth-gate', 'settings-dialog'])('%s uses BrandLogo', (n) => {
    const src = readFileSync(join(root, 'components', `${n}.tsx`), 'utf8')
    expect(src).toContain("import { BrandLogo } from '@/components/brand-logo'")
    expect(src).toContain('<BrandLogo')
  })
  it('logo assets exist and are PNGs', () => {
    expect(isPng(join(root, 'public/logo.png'))).toBe(true)
    expect(isPng(join(root, 'desktop/splash/logo.png'))).toBe(true)
    expect(isPng(join(root, 'desktop/app-icon.png'))).toBe(true)
  })
  it('decorative prop hides the image from screen readers', () => {
    const named = BrandLogo({ size: 20 }).props
    const quiet = BrandLogo({ size: 20, decorative: true }).props
    expect(named.alt).toBe('Visio-IT VMS')
    expect(named['aria-hidden']).toBeUndefined()
    expect(quiet.alt).toBe('')
    expect(quiet['aria-hidden']).toBe(true)
  })
})
