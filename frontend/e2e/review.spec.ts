import { test, expect, type Page } from '@playwright/test'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { createInterface } from 'node:readline'
import { createServer, type ViteDevServer } from 'vite'

let backend: ReturnType<typeof spawn>
let lines: AsyncIterator<string>
let vite: ViteDevServer
let api: string

async function ready() {
  const { value } = await lines.next()
  if (!value || !/^http:\/\/127\.0\.0\.1:\d+$/.test(value)) throw Error('Test backend unavailable')
  return value
}

test.beforeAll(async () => {
  const python = process.platform === 'win32' ? '../backend/.venv/Scripts/python.exe' : '../backend/.venv/bin/python'
  backend = spawn(python, ['../scripts/browser_server.py'], { stdio: ['pipe', 'pipe', 'inherit'] })
  lines = createInterface({ input: backend.stdout! })[Symbol.asyncIterator]()
  api = await ready()
  process.env.VITE_API_URL = api
  vite = await createServer({
    server: { host: '127.0.0.1', port: 5173, strictPort: true },
  })
  await vite.listen()
})

test.beforeEach(async ({ page }) => {
  await page.route(url => url.pathname.startsWith('/documents'), route =>
    new URL(route.request().url()).origin === api ? route.continue() : route.abort())
})

test.afterAll(async () => {
  await vite?.close()
  if (backend?.exitCode === null) {
    backend.stdin!.end()
    const [code] = await once(backend, 'exit')
    expect(code).toBe(0)
  }
})

async function upload(page: Page, name: string, color = '#e64825') {
  const base64 = await page.evaluate(fill => {
    const canvas = document.createElement('canvas')
    canvas.width = 800
    canvas.height = 400
    const ctx = canvas.getContext('2d')!
    ctx.fillStyle = fill
    ctx.fillRect(0, 0, 800, 400)
    return canvas.toDataURL().split(',')[1]
  }, color)
  await page.locator('input[type=file]').setInputFiles({
    name, mimeType: 'image/png', buffer: Buffer.from(base64, 'base64'),
  })
  await expect(page.getByRole('heading', { name })).toBeVisible()
  await expect(page.locator('canvas')).toBeVisible()
}

async function draw(page: Page) {
  const box = (await page.locator('canvas').boundingBox())!
  await page.mouse.move(box.x + box.width * .75, box.y + box.height * .75)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width * .25, box.y + box.height * .25, { steps: 5 })
  await page.mouse.up()
  await expect(page.getByRole('textbox')).toBeVisible()
}

test('upload, annotate, reload, restart the API and delete', async ({ page }) => {
  await page.goto('/')
  await upload(page, 'proof.png')
  await expect(page).toHaveURL(/\?document=[a-f0-9-]{36}$/)
  await draw(page)
  await page.getByRole('textbox').fill('Move the caption')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.locator('li')).toContainText('Move the caption')
  await page.reload()
  await expect(page.locator('li')).toContainText('Move the caption')
  backend.stdin!.write('restart\n')
  expect(await ready()).toBe(api)
  await page.reload()
  await expect(page.locator('li')).toContainText('Move the caption')
  await page.getByRole('button', { name: 'Delete' }).click()
  await expect(page.getByText('No saved annotations yet.')).toBeVisible()
  await page.reload()
  await expect(page.getByText('No saved annotations yet.')).toBeVisible()
})

function gate() {
  let release!: () => void
  const wait = new Promise<void>(resolve => { release = resolve })
  return { wait, release }
}

test('late creates and deletes stay on the original document', async ({ page }) => {
  await page.goto('/')
  await upload(page, 'first.png')
  const first = page.getByRole('button', { name: /first.png/ })
  await upload(page, 'second.png')
  const second = page.getByRole('button', { name: /second.png/ })
  const notes = page.locator('li')
  const posted = gate(), releaseSave = gate(), deleted = gate(), releaseDelete = gate()
  await page.route(api + '/documents/*/annotations**', async route => {
    const method = route.request().method()
    if (method !== 'POST' && method !== 'DELETE') return route.fallback()
    const response = await route.fetch()
    const saving = method === 'POST'
    if (saving) posted.release()
    else deleted.release()
    await (saving ? releaseSave.wait : releaseDelete.wait)
    await route.fulfill({ response })
  })
  await draw(page)
  await page.getByRole('textbox').fill('Only on second')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await posted.wait
  await expect(notes).toHaveCount(0)
  await first.click()
  await expect(page.locator('canvas')).toBeVisible()
  releaseSave.release()
  await expect(second).not.toContainText('Draft')
  await expect(notes).toHaveCount(0)
  await second.click()
  await expect(notes).toContainText('Only on second')
  await page.getByText('Delete', { exact: true }).click()
  await deleted.wait
  await expect(notes).toHaveCount(1)
  await first.click()
  await expect(page.locator('canvas')).toBeVisible()
  await expect(notes).toHaveCount(0)
  await second.click()
  await expect(page.getByRole('status')).toBeVisible()
  releaseDelete.release()
  await expect(page.getByText('No saved annotations yet.')).toBeVisible()
})

test('failed save keeps comment and failed delete keeps the saved note', async ({ page }) => {
  await page.goto('/')
  await upload(page, 'retry.png')
  await draw(page)
  await page.getByRole('textbox').fill('Keep this draft')
  const save = page.getByRole('button', { name: 'Save', exact: true })
  const fail = { status: 503, json: { detail: 'Unavailable' } }
  await page.route(api + '/documents/*/annotations', route => route.fulfill(fail), { times: 1 })
  await save.click()
  await expect(page.getByRole('alert')).toHaveText('Unavailable')
  await expect(page.getByRole('textbox')).toHaveValue('Keep this draft')
  await expect(page.locator('li')).toHaveCount(0)
  await save.click()
  await expect(page.locator('li')).toContainText('Keep this draft')
  await page.route(api + '/documents/*/annotations/*', route => route.fulfill(fail), { times: 1 })
  await page.getByText('Delete', { exact: true }).click()
  await expect(page.getByRole('alert')).toHaveText('Unavailable')
  await expect(page.locator('li')).toHaveCount(1)
})

test('signed download renews once and stops on repeated denial', async ({ page }) => {
  await page.goto('/')
  let denied = 0, links = 0
  page.on('request', req => { if (req.url().endsWith('/image-url')) links++ })
  const objects = /\/review-test-[a-f0-9]+\/documents\//
  await page.route(objects, async route => {
    denied++
    if (denied === 2) return route.continue()
    await route.fulfill({ status: 403, headers: { 'access-control-allow-origin': 'http://127.0.0.1:5173' } })
  })
  await upload(page, 'renew.png')
  expect(links).toBe(2)
  await page.reload()
  await expect(page.getByRole('alert')).toContainText('Image download failed')
  expect(links).toBe(4)
  await page.unroute(objects)
  await page.getByText('Retry', { exact: true }).click()
  await expect(page.locator('canvas')).toBeVisible()
})

test('a delayed read cannot replace the active image or its annotations', async ({ page }) => {
  await page.goto('/')
  await upload(page, 'slow.png')
  const slowURL = new URL(page.url())
  await upload(page, 'fast.png', '#247451')
  const fastURL = page.url()
  await draw(page)
  await page.getByRole('textbox').fill('Fast only')
  await page.getByText('Save', { exact: true }).click()
  await expect(page.locator('li')).toHaveCount(1)
  const started = gate(), release = gate(), done = gate()
  await page.route(api + '/documents/' + slowURL.searchParams.get('document') + '/annotations', async route => {
    const response = await route.fetch()
    started.release()
    await release.wait
    try {
      await route.fulfill({ response })
    } finally {
      done.release()
    }
  }, { times: 1 })
  await page.getByRole('button', { name: /slow.png/ }).click()
  await started.wait
  await page.getByRole('button', { name: /fast.png/ }).click()
  await expect(page.locator('li')).toContainText('Fast only')
  release.release()
  await done.wait
  await expect(page).toHaveURL(fastURL)
  await expect(page.locator('li')).toContainText('Fast only')
  await page.goBack()
  await expect(page).toHaveURL(slowURL.toString())
  await expect(page.getByText('No saved annotations yet.')).toBeVisible()
  await page.goForward()
  await expect(page.locator('li')).toContainText('Fast only')
})

test('cross-origin canvas stays readable and normalized when resized', async ({ page }) => {
  await page.goto('/')
  const download = page.waitForResponse(response => response.url().includes('/original.png?'))
  await upload(page, 'pixels.png')
  const image = await download
  expect(await image.headerValue('access-control-allow-origin')).toBe('http://127.0.0.1:5173')
  await draw(page)
  await page.getByRole('textbox').fill('Check geometry after resize')
  await page.getByText('Save', { exact: true }).click()
  await expect(page.locator('li')).toHaveCount(1)
  const canvas = page.locator('canvas')
  for (const width of [1350, 1010, 410]) {
    await page.setViewportSize({ width, height: 820 })
    await expect.poll(() => canvas.evaluate(el => {
      const c = el as HTMLCanvasElement
      const ctx = c.getContext('2d')!
      const box = c.getBoundingClientRect()
      const pixel = (x: number, y: number) => Array.from(ctx.getImageData(x, y, 1, 1).data)
      return [
        c.width === Math.round(box.width * 2),
        pixel(2, 2),
        pixel(c.width / 4 + 6, c.height / 4 + 6),
        document.body.scrollWidth <= window.innerWidth,
      ]
    })).toEqual([true, [230, 72, 37, 255], [134, 72, 36, 255], true])
  }
})

test('list, upload and storage failures have recovery paths', async ({ page }) => {
  await page.route(api + '/documents', route =>
    route.fulfill({ status: 503, json: { detail: 'List unavailable' } }), { times: 1 })
  await page.goto('/')
  await expect(page.getByRole('alert')).toContainText('List unavailable')
  await page.getByText('Reload list').click()
  await expect(page.getByText('Upload image', { exact: false }).first()).toBeEnabled()
  await page.locator('input[type=file]').setInputFiles({
    name: 'invalid.png', mimeType: 'image/png', buffer: Buffer.from('invalid content'),
  })
  await expect(page.getByRole('alert')).toContainText('Expected a PNG')
  await upload(page, 'recover.png')
  await page.route(/\/review-test-[a-f0-9]+\/documents\//, route =>
    route.fulfill({ status: 503, headers: { 'access-control-allow-origin': 'http://127.0.0.1:5173' } }),
    { times: 1 })
  await page.reload()
  await expect(page.getByRole('alert')).toContainText('Image download failed')
  await page.getByText('Retry', { exact: true }).click()
  await expect(page.locator('canvas')).toBeVisible()
})

test('real SeaweedFS expiry triggers just one new signature', async ({ page }) => {
  await page.goto('/')
  const statuses: number[] = []
  let signatures = 0
  page.on('request', request => { if (request.url().endsWith('/image-url')) signatures++ })
  await page.route(/\/review-test-[a-f0-9]+\/documents\//, async route => {
    // The isolated server signs for three seconds. Hold only the first download.
    if (!statuses.length) await new Promise(resolve => setTimeout(resolve, 4100))
    const response = await route.fetch()
    statuses.push(response.status())
    await route.fulfill({ response })
  })
  await upload(page, 'expired.png')
  expect(statuses).toEqual([403, 200])
  expect(signatures).toBe(2)
})

test('late upload does not steal selection, and switching preserves drafts', async ({ page }) => {
  await page.goto('/')
  await upload(page, 'prior.png')
  await upload(page, 'draft.png')
  await draw(page)
  await page.getByRole('textbox').fill('Remember me')
  const uploaded = gate(), release = gate()
  await page.route(api + '/documents', async route => {
    const response = await route.fetch()
    uploaded.release()
    await release.wait
    await route.fulfill({ response })
  }, { times: 1 })
  await page.locator('input[type=file]').setInputFiles({
    name: 'late.png', mimeType: 'image/png',
    buffer: Buffer.from(await page.locator('canvas').evaluate(el =>
      (el as HTMLCanvasElement).toDataURL().split(',')[1]), 'base64'),
  })
  await uploaded.wait
  await page.getByRole('button', { name: /prior.png/ }).click()
  release.release()
  await expect(page.getByRole('button', { name: /late.png/ })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'prior.png' })).toBeVisible()
  await page.getByRole('button', { name: /draft.png/ }).click()
  await expect(page.getByRole('textbox')).toHaveValue('Remember me')
})
