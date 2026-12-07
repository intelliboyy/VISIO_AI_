// Pitch-round demo script (spec §5, stages 1–5) on the real stack started by global-setup.ts.
// One browser session for the whole script (serial): first-run setup → wall → add camera → intrusion analysis →
// event with evidence clip → acknowledge → stop (AI idle) → counting → roles.
import { expect, test, type Page } from '@playwright/test'

test.use({ baseURL: process.env.E2E_BASE_URL })
test.describe.configure({ mode: 'serial' })

const ADMIN = { username: 'admin', password: 'demo-e2e-password-1', name: 'Alex Morgan', org: 'Acme Steel Works' }
let page: Page

test.beforeAll(async ({ browser }) => {
  page = await browser.newPage()
})
test.afterAll(async () => { await page.close() })

async function nav(label: string) {
  await page.getByRole('link', { name: label, exact: true }).first().click()
}

test('first start: create the administrator, dashboard shows name and company', async () => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Set up your control room' })).toBeVisible()
  await page.getByLabel('Your name').fill(ADMIN.name)
  await page.getByLabel('Company / industry name').fill(ADMIN.org)
  await page.getByLabel('Username').fill(ADMIN.username)
  await page.getByLabel('Password', { exact: true }).fill(ADMIN.password)
  await page.getByLabel('Repeat password').fill(ADMIN.password)
  await page.getByRole('button', { name: 'Create account' }).click()
  await expect(page.locator('.user-name')).toContainText(ADMIN.name)
  await expect(page.locator('.user-name')).toContainText('Administrator')
  await expect(page.getByText(ADMIN.org).first()).toBeVisible()
  await expect(page.getByText('AI idle').first()).toBeVisible()                 // stage 1: no analysis running
})

test('stage 1: the wall plays live video within the live budget', async () => {
  // more cameras (the same sample clip, as file cameras) — registered through the API with this session's cookie
  for (let i = 1; i <= 5; i++) {
    const r = await page.request.post('/api/v1/cameras', { data: { name: `Plaza replay ${i}`, source_type: 'file', file: { path: 'vtest.avi', loop: true }, group: 'Demo' } })
    expect(r.status(), await r.text()).toBe(201)
  }
  await page.goto('/monitor/')
  await expect.poll(() => page.locator('.wall-tile').count(), { message: 'camera tiles on the wall' }).toBeGreaterThanOrEqual(6)
  await expect.poll(async () => page.evaluate(() => [...document.querySelectorAll('video')].filter((v) => v.videoWidth > 0 && !v.paused).length),
    { timeout: 60_000, message: 'live WebRTC video playing on the wall' }).toBeGreaterThan(0)
  const budget = await page.evaluate(() => /(\d+)\s*\/\s*(\d+) live tiles/.exec(document.body.innerText))
  if (budget) expect(Number(budget[1])).toBeLessThanOrEqual(Number(budget[2]))
  await expect(page.getByText('Live link').first()).toBeVisible()                           // realtime WebSocket connected
})

test('stage 1: add a camera directly (no Test connection step), the server checks it and shows online', async () => {
  await page.goto('/cameras/')
  await page.getByRole('button', { name: 'Add camera' }).click()
  await page.getByRole('tab', { name: /file/i }).click()
  await page.locator('.video-file-option').filter({ hasText: 'dog' }).locator('input').check()
  // the first file comes pre-selected: leave only this one, or the editor offers a batch ("Add 2 cameras")
  for (const other of await page.locator('.video-file-option').filter({ hasNotText: 'dog' }).locator('input').all()) await other.uncheck()
  await page.getByLabel('Camera name').fill('Loading bay replay')
  await expect(page.getByRole('button', { name: 'Test connection' })).toHaveCount(0)             // the manual test step is gone
  await expect(page.getByText('Connection has not been tested yet')).toHaveCount(0)
  await page.locator('.editor-footer').getByRole('button', { name: 'Add camera' }).click()      // saves at once
  await expect(page.getByText('Loading bay replay').first()).toBeVisible()
  const row = page.locator('tr', { hasText: 'Loading bay replay' })                             // server-side check: connecting -> online
  await expect(row.locator('.camera-status-pill')).toHaveText(/Online/, { timeout: 60_000 })
})

test('stages 2–3: intrusion analysis → event with annotated snapshot and evidence clip → acknowledge', async () => {
  await page.goto('/analytics/new/')
  await page.getByRole('button', { name: /Restricted Zone Intrusion/ }).click()
  await page.getByRole('button', { name: /Demo camera \(sample video\)/ }).click()
  const dwell = page.locator('.qs-panel[aria-label="Settings"] input[type="number"]').first()
  await dwell.fill('2')                                                                         // short dwell for the demo
  await expect(page.locator('.qs-capacity')).toBeVisible({ timeout: 30_000 })                   // capacity prediction shown
  await page.getByRole('button', { name: 'Start analysis' }).click()
  await expect(page).toHaveURL(/\/analytics\/session\/\?id=ses_/)
  await expect(page.getByText(/running|degraded/i).first()).toBeVisible({ timeout: 60_000 })
  const snap = page.locator('.sv-snap-btn').first()
  await expect(snap).toBeVisible({ timeout: 90_000 })                                          // first event, snapshot saved
  await snap.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('heading', { name: /intrusion/i })).toBeVisible()
  const video = dialog.locator('.clip-stage video')
  await expect(video).toBeVisible({ timeout: 90_000 })                                         // pending → ready by itself
  await expect.poll(async () => video.evaluate((v: HTMLVideoElement) => (v.readyState >= 2 ? v.duration : 0)), { timeout: 30_000 }).toBeGreaterThan(3)
  await dialog.getByRole('button', { name: 'Alert' }).click()
  await dialog.getByRole('button', { name: 'Acknowledge' }).click()
  await expect(dialog.getByText('acknowledged')).toBeVisible()
  await page.keyboard.press('Escape')
})

test('stage 4: stop the analysis → AI idle; System page shows the detector', async () => {
  await page.locator('.sv-stop').click()
  await expect(page.getByText(/stopped/i).first()).toBeVisible({ timeout: 30_000 })
  await page.goto('/')
  await expect(page.getByText('AI idle').first()).toBeVisible({ timeout: 30_000 })
  await nav('System health')
  await expect(page.getByRole('heading', { name: 'Detector' })).toBeVisible()
  await expect(page.locator('.detector-summary')).toContainText(/YOLOX-/)
})

test('stage 5: switch to counting → counts increase on the walkway footage', async () => {
  await page.goto('/analytics/new/')
  await page.getByRole('button', { name: /Counting/ }).click()
  await page.getByRole('button', { name: /Demo camera \(sample video\)/ }).click()
  await page.getByRole('button', { name: 'Start analysis' }).click()
  await expect(page).toHaveURL(/\/analytics\/session\/\?id=ses_/)
  await expect.poll(async () => {
    const t = await page.locator('.sv-counts').first().textContent().catch(() => '')
    const m = /IN (\d+) · OUT (\d+)/.exec(t ?? '')
    return m ? Number(m[1]) + Number(m[2]) : 0
  }, { timeout: 120_000, message: 'people counted crossing the middle line' }).toBeGreaterThan(0)
  await page.locator('.sv-stop').click()
})

test('roles: a viewer sees no admin pages and cannot change cameras', async ({ browser }) => {
  const r = await page.request.post('/api/v1/users', { data: { username: 'vera', name: 'Vera Viewer', role: 'viewer', password: 'viewer-pass-123' } })
  expect(r.status()).toBe(201)
  const viewer = await browser.newPage()
  await viewer.goto('/')
  await viewer.getByLabel('Username').fill('vera')
  await viewer.getByLabel('Password').fill('viewer-pass-123')
  await viewer.getByRole('button', { name: 'Sign in' }).click()
  await expect(viewer.locator('.user-name')).toContainText('Viewer')
  await expect(viewer.getByRole('link', { name: 'Users', exact: true })).toHaveCount(0)
  await expect(viewer.getByRole('link', { name: 'New analysis', exact: true })).toHaveCount(0)
  const denied = await viewer.request.post('/api/v1/cameras', { data: { name: 'Nope', source_type: 'file', file: { path: 'vtest.avi' } } })
  expect(denied.status()).toBe(403)
  await viewer.close()
})
