// Reports page on the real stack: timeline bars for the demo camera's events, the export dialog, its live preview and download links.
// Runs after demo.spec.ts (alphabetical order, same stack and data folder): that script leaves the admin account and the intrusion event(s).
import { expect, test } from '@playwright/test'

test.use({ baseURL: process.env.E2E_BASE_URL })

const ADMIN = { username: 'admin', password: 'demo-e2e-password-1' }

test('reports: timeline bars, export dialog preview and download links', async ({ page }) => {
  const login = await page.request.post('/api/v1/auth/login', { data: ADMIN })
  expect(login.status(), await login.text()).toBe(200)
  await expect.poll(async () => (await (await page.request.get('/api/v1/events?limit=1')).json()).items.length, { message: 'demo.spec leaves at least one event' }).toBeGreaterThan(0)

  await page.goto('/')
  await page.getByRole('link', { name: 'Reports', exact: true }).first().click()
  await expect(page.getByRole('heading', { name: 'Reports' })).toBeVisible()
  await page.getByRole('button', { name: 'Last 6 months' }).first().click()

  const bars = page.getByRole('button', { name: /: \d+ events?$/ })
  await expect(bars.first()).toBeVisible()
  const withEvents = page.getByRole('button', { name: /: [1-9]\d* events?$/ })
  await expect(withEvents.first()).toBeVisible()                                  // at least one bar carries the demo camera's events
  await withEvents.first().click()                                                // narrows the list below to that bucket
  await expect(page.getByRole('table').first()).toBeVisible()
  await expect(page.getByRole('button', { name: 'Clear selection' })).toBeVisible()
  await page.getByRole('button', { name: 'Clear selection' }).click()

  await page.getByRole('button', { name: /^Export/ }).click()
  const dialog = page.getByRole('dialog', { name: 'Export events' })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByText(/\d+ events? ·.*snapshots?.* · about /)).toBeVisible()        // live preview: count + size
  const zip = dialog.getByRole('link', { name: 'Download ZIP' })
  const href = (await zip.getAttribute('href')) ?? ''
  expect(href).toMatch(/^\/api\/v1\/events\/export\.zip\?from=\d{4}-\d{2}-\d{2}&to=\d{4}-\d{2}-\d{2}$/)
  await dialog.getByLabel('Include video clips').check()
  await expect(zip).toHaveAttribute('href', /&include_clips=true$/)
  const csv = dialog.getByRole('link', { name: 'CSV only' })
  await expect(csv).toHaveAttribute('href', /^\/api\/v1\/events\/export\.csv\?from=\d{4}-\d{2}-\d{2}&to=\d{4}-\d{2}-\d{2}$/)

  const resp = await page.request.get((await zip.getAttribute('href'))!)               // the link really serves a zip
  expect(resp.status()).toBe(200)
  expect(resp.headers()['content-type']).toContain('application/zip')
})
