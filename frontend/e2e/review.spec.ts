/** Exercise the browser against isolated services controlled through scripts/browser_server.py. */

import { test, expect, type Page } from '@playwright/test'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { createInterface } from 'node:readline'
import { createServer, type ViteDevServer } from 'vite'

let backend: ReturnType<typeof spawn>
let lines: AsyncIterator<string>
let vite: ViteDevServer
let api: string
let secondary: string

async function ready() {
  const { value } = await lines.next()
  const addresses = value?.split(' ') ?? []
  if (addresses.length !== 2 || addresses.some((url: string) => !/^http:\/\/127\.0\.0\.1:\d+$/.test(url)))
    throw Error('Test backend unavailable')
  secondary = addresses[1]
  expect(secondary).not.toBe(addresses[0])
  return addresses[0]
}

test.beforeAll(async () => {
  test.setTimeout(100000)
  const python = process.platform === 'win32' ? '../backend/.venv/Scripts/python.exe' : '../backend/.venv/bin/python'
  backend = spawn(python, ['../scripts/browser_server.py'], { stdio: ['pipe', 'pipe', 'inherit'] })
  lines = createInterface({ input: backend.stdout! })[Symbol.asyncIterator]()
  api = await ready()
  process.env.VITE_API_URL = api
  vite = await createServer({
    server: { host: '127.0.0.1', port: 15175, strictPort: true },
  })
  await vite.listen()
})

const origin = 'http://127.0.0.1:5173'

async function register(page: Page, name: string) {
  const email = crypto.randomUUID() + '@test.example'
  const headers = { Origin: origin, 'X-Review-CSRF': 'sign-in' }
  const password = crypto.randomUUID()
  const result = await page.request.post(api + '/auth/register', { headers, data: { email, name, password } })
  expect(result.status()).toBe(202)
  const login = await page.request.post(api + '/auth/login', { headers, data: { email, password } })
  expect(login.status()).toBe(200)
  return email
}

/** Simulate private code delivery through the test harness while keeping redemption on the public API. */
async function mailbox(page: Page) {
  const { id, csrf } = await (await page.request.get(api + '/auth/me')).json()
  const code = crypto.randomUUID()
  backend.stdin!.write('mailbox ' + id + ' ' + code + '\n')
  expect((await lines.next()).value).toBe('delivered')
  return { code, csrf }
}

async function invite(owner: Page, peer: Page, all = false) {
  const email = await register(peer, 'Partner')
  const delivery = await mailbox(peer)
  const confirmation = await peer.request.post(api + '/auth/verify-email', {
    headers: { Origin: origin, 'X-Review-CSRF': delivery.csrf }, data: { code: delivery.code },
  })
  expect(confirmation.status()).toBe(200)
  const { csrf } = await (await owner.request.get(api + '/auth/me')).json()
  const docs = await (await owner.request.get(api + '/documents')).json()
  for (const doc of all ? docs : docs.slice(0, 1)) {
    const result = await owner.request.put(api + '/documents/' + doc.series_id + '/collaborators', {
      headers: { Origin: origin, 'X-Review-CSRF': csrf }, data: { email, role: 'reviewer' },
    })
    expect(result.status()).toBe(204)
  }
}

test.beforeEach(async ({ page }) => {
  await register(page, 'Alex')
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
  return Buffer.from(base64, 'base64')
}

async function draw(page: Page) {
  const box = (await page.locator('.stage canvas, [data-page][aria-current] canvas').boundingBox())!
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

/** Hold a specific response until navigation or a competing operation has happened. */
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
    })).toEqual([true, [230, 72, 37, 255], [82, 15, 22, 255], true])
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

async function downloaded(page: Page, name: string) {
  const event = page.waitForEvent('download')
  await page.getByRole('button', { name }).click()
  const file = await event
  const chunks: Buffer[] = []
  for await (const chunk of await file.createReadStream()) chunks.push(chunk)
  return { name: file.suggestedFilename(), bytes: Buffer.concat(chunks) }
}

test('download retains the source bytes and PNG includes only saved marks at full resolution', async ({ page }) => {
  await page.goto('/')
  const original = await upload(page, 'render.png')
  await draw(page)
  await page.getByRole('textbox').fill('Saved mark')
  await page.getByText('Save', { exact: true }).click()
  await expect(page.getByText('Annotation saved.')).toBeVisible()
  await page.getByRole('button', { name: 'Zoom in' }).click()
  await draw(page)
  const png = await downloaded(page, 'Export PNG')
  expect(png.name).toBe('render-annotated.png')
  const pixels = await page.evaluate(async base64 => {
    const image = new Image()
    image.src = 'data:image/png;base64,' + base64
    await image.decode()
    const c = document.createElement('canvas')
    c.width = image.width
    c.height = image.height
    const ctx = c.getContext('2d')!
    ctx.drawImage(image, 0, 0)
    const pixel = (x: number, y: number) => Array.from(ctx.getImageData(x, y, 1, 1).data)
    const number = ctx.getImageData(206, 105, 12, 14).data.some((value, i) => i % 4 === 1 && value > 190)
    return [c.width, c.height, pixel(204, 104), number, pixel(400, 100), pixel(300, 150), pixel(400, 200)]
  }, png.bytes.toString('base64'))
  expect(pixels.slice(0, 4)).toEqual([800, 400, [82, 15, 22, 255], true])
  expect((pixels[4] as number[])[0]).toBeLessThan(180)
  expect(pixels[5]).toEqual(pixels[6]) // unsaved rectangle omitted
  await page.reload()
  const source = await downloaded(page, 'Download original')
  expect(source.name).toBe('render.png')
  expect(source.bytes.equals(original)).toBe(true)
})

test('zoom, pan, draw in reverse, then fit to the full image', async ({ page }) => {
  await page.goto('/')
  await upload(page, 'zoom.png')
  await pointAt(page, .3, .4)
  await page.mouse.wheel(0, -2400)
  await expect(page.getByText('500%')).toBeVisible()
  await page.mouse.wheel(0, 2400)
  await expect(page.getByText('100%')).toBeVisible()
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await button('Zoom in').click()
  await button('Zoom in').click()
  await button('Zoom out').click()
  await expect(page.getByText('200%')).toBeVisible()
  await button('Pan').click()
  const box = (await page.locator('.stage canvas, [data-page][aria-current] canvas').boundingBox())!
  await page.mouse.move(box.x + box.width * .25, box.y + box.height * .75)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width * .75, box.y + box.height * .25)
  await page.mouse.up()
  await expect(page.getByRole('textbox')).toHaveCount(0)
  await button('Pan').click()
  await draw(page)
  await page.getByRole('textbox').fill('Lower left')
  const post = page.waitForRequest(req => req.method() === 'POST' && req.url().endsWith('/annotations'))
  await button('Save').click()
  const rect = (await post).postDataJSON()
  expect(rect.x).toBeCloseTo(.125)
  expect(rect.y).toBeCloseTo(.625)
  expect(rect.width).toBeCloseTo(.25)
  expect(rect.height).toBeCloseTo(.25)
  await button('Fit to view').click()
  await expect(button('Pan')).toBeDisabled()
  await expect.poll(() => page.locator('canvas').evaluate(c => {
    const canvas = c as HTMLCanvasElement
    return [...canvas.getContext('2d')!.getImageData(canvas.width / 8 + 7, canvas.height * .625 + 7, 1, 1).data]
  })).toEqual([82, 15, 22, 255])
})

test('two FastAPI processes relay changes, tolerate duplicates and recover missed events', async ({ page, browser }) => {
  test.setTimeout(90000)
  const sockets: string[] = []
  page.on('websocket', ws => { if (ws.url().endsWith('/live')) sockets.push(ws.url()) })
  await page.goto('/')
  await upload(page, 'separate.png')
  await upload(page, 'shared.png')
  const shared = page.url()
  const other = await browser.newPage()
  const frames: string[] = []
  try {
    // Direct both transports in this browser to the second process.
    await other.addInitScript(({ first, second }) => {
      const request = window.fetch
      window.fetch = (input, init) => request(typeof input === 'string'
        ? input.replace(first, second) : input, init)
      window.WebSocket = class extends WebSocket {
        constructor(url: string | URL, protocols?: string | string[]) {
          super(String(url).replace(first.replace('http:', 'ws:'), second.replace('http:', 'ws:')), protocols)
          if (this.url.endsWith('/live')) this.addEventListener('message', event => {
            if (event.isTrusted && JSON.parse(event.data).type === 'annotation.created')
              this.dispatchEvent(new MessageEvent('message', { data: event.data }))
          })
        }
      }
    }, { first: api, second: secondary })
    await other.route(url => url.pathname.startsWith('/documents'), route =>
      new URL(route.request().url()).origin === secondary ? route.continue() : route.abort())
    other.on('websocket', ws => {
      if (!ws.url().endsWith('/live')) return
      expect(new URL(ws.url()).origin).toBe(secondary.replace('http:', 'ws:'))
      ws.on('framereceived', frame => frames.push(JSON.parse(frame.payload.toString()).type))
    })
    await invite(page, other, true)
    await other.goto(shared)
    const live = (p: Page) => expect(p.locator('.connection')).toHaveText('Live')
    await live(page)
    expect(sockets.at(-1)).toBe(api.replace('http:', 'ws:') + '/documents/' + new URL(shared).searchParams.get('document') + '/live')
    await live(other)
    await expect(other.locator('.reviewers span')).toHaveCount(2)
    await pointAt(page, .35, .65)
    await expectCursor(other, 35, 65)
    const save = async (p: Page, text: string) => {
      await draw(p)
      await p.getByRole('textbox').fill(text)
      await p.getByText('Save', { exact: true }).click()
      await expect(p.locator('li')).toHaveText([new RegExp(text)])
    }
    await save(page, 'Across processes')
    await expect(other.locator('li')).toHaveText([/Across processes/])
    expect(frames).toContain('annotation.created')
    await page.getByText('Delete', { exact: true }).click()
    await expect(other.locator('li')).toHaveCount(0)
    await save(other, 'Peer authored')
    await expect(page.locator('li')).toContainText('Peer authored')
    const deleted = other.waitForResponse(r => r.request().method() === 'DELETE')
    await other.getByText('Delete', { exact: true }).click()
    expect((await deleted).url()).toContain(secondary)
    await expect(page.locator('li')).toHaveCount(0)
    await expect(other.locator('li')).toHaveCount(0)

    backend.stdin!.write('offline\n')
    for (const p of [page, other]) await expect(p.locator('.connection')).toHaveText('Reconnecting…')
    await save(page, 'Persisted during interruption')
    backend.stdin!.write('online\n')
    await live(other)
    await live(page)
    await expect(other.locator('.reviewers span')).toHaveCount(2)
    await pointAt(page, .55, .35)
    await expectCursor(other, 55, 35)
    await expect(other.locator('li')).toHaveText([/Persisted during interruption/])
    await other.getByRole('button', { name: /separate.png/ }).click()
    await live(other)
    await expect(other.locator('.reviewers span')).toHaveCount(1)
    await expect(other.locator('.remote-cursor')).toHaveCount(0)
    await save(other, 'Separate document')
    await expect(page.locator('li')).toHaveText([/Persisted during interruption/])
    await other.getByRole('button', { name: /shared.png/ }).click()
    await live(other)
    await expect(other.locator('li')).toHaveText([/Persisted during interruption/])
  } finally {
    backend.stdin!.write('online\n')
    await other.close()
  }
})

async function pointAt(page: Page, x: number, y: number) {
  const box = (await page.locator('.stage canvas, [data-page][aria-current] canvas').boundingBox())!
  await page.mouse.move(box.x + box.width * x, box.y + box.height * y)
}

async function expectCursor(page: Page, x: number, y: number) {
  await expect.poll(() => page.evaluate(() => {
    const canvas = document.querySelector('.stage canvas, [data-page][aria-current] canvas')!.getBoundingClientRect()
    const pointer = document.querySelector('.remote-cursor')?.getBoundingClientRect()
    if (!pointer) return null
    return [Math.round(100 * (pointer.left - canvas.left) / canvas.width),
      Math.round(100 * (pointer.top - canvas.top) / canvas.height)]
  })).toEqual([x, y])
}

test('reviewers keep historical discussions when a new version arrives', async ({ page, browser }) => {
  await page.goto('/')
  const original = await upload(page, 'history.png')
  const initial = page.url()
  const library = await page.context().newPage()
  const peer = await browser.newPage()
  const events: string[] = []
  peer.on('websocket', socket => {
    if (socket.url().endsWith('/live')) socket.on('framereceived', frame =>
      events.push(JSON.parse(frame.payload.toString()).type))
  })
  try {
    await library.goto('/')
    const inactive = library.getByRole('button', { name: /history.png/ })
    await expect(inactive).toBeVisible()
    await invite(page, peer)
    await peer.goto(initial)
    await expect(peer.locator('.reviewers span')).toHaveCount(2)
    await draw(page)
    await page.getByRole('textbox').fill('Check the caption')
    await page.getByText('Save', { exact: true }).click()
    await peer.locator('summary').click()
    await peer.getByRole('textbox', { name: 'Reply' }).fill('Please revise')
    await peer.getByText('Post reply').click()
    await expect(page.locator('summary')).toHaveText('Replies (1)')
    await page.locator('summary').click()
    await expect(page.locator('article')).toContainText('Please revise')
    await expect(page.getByText('Delete', { exact: true })).toHaveCount(0)
    await page.getByRole('button', { name: 'Resolve', exact: true }).click()
    await expect(peer.getByText('Reopen')).toBeVisible()
    expect(events).toContain('annotation.updated')
    const filter = peer.getByLabel('Filter discussions')
    await filter.selectOption('Open')
    await expect(peer.locator('li')).toHaveCount(0)
    await filter.selectOption('Resolved')
    await peer.getByText('Reopen').click()
    await expect(page.getByRole('button', { name: 'Resolve', exact: true })).toBeVisible()
    await filter.selectOption('All')
    const picking = page.waitForEvent('filechooser')
    await page.getByText('Upload New Version').click()
    const revised = await page.evaluate(() => document.createElement('canvas').toDataURL().split(',')[1])
    await (await picking).setFiles({ name: 'revision.png', mimeType: 'image/png', buffer: Buffer.from(revised, 'base64') })
    await page.getByLabel('Revision notes (optional)').fill('Updated caption')
    await page.getByText('Confirm upload').click()
    await expect(page.locator('.versions')).toContainText('Updated caption')
    await expect(page.locator('.viewer h2')).toContainText('revision.png')
    await expect(page.getByText('No saved annotations yet.')).toBeVisible()
    await expect(peer.getByText('Open newer version 2')).toBeVisible()
    expect(events).toContain('version.ready')
    await inactive.click()
    await expect(library.locator('.viewer h2')).toContainText('revision.png')
    await expect(peer.locator('.viewer h2')).toContainText('history.png')
    await expect(peer.locator('li')).toContainText('Check the caption')
    await expect(peer.locator('.reviewers span')).toHaveCount(1)
    await peer.getByText('Open newer version 2').click()
    await expect(peer.getByText('No saved annotations yet.')).toBeVisible()
    await page.getByLabel('Version History').selectOption(new URL(initial).searchParams.get('document')!)
    await expect(page).toHaveURL(/version=/)
    await page.reload()
    await page.locator('summary').click()
    await expect(page.locator('article')).toContainText('Please revise')
    const file = await downloaded(page, 'Download original')
    expect(file.name).toBe('history.png')
    expect(file.bytes.equals(original)).toBe(true)
    await peer.goto(initial)
    await expect(peer.locator('.viewer h2')).toContainText('revision.png')
    await expect(peer.locator('li')).toHaveCount(0)
  } finally {
    await library.close()
    await peer.close()
  }
})

test('authenticated sharing, corrections, links and live revocation', async ({ page, browser }) => {
  test.setTimeout(120000)
  const editor = await browser.newPage()
  const email = crypto.randomUUID() + '@test.example'
  const password = crypto.randomUUID()
  try {
    await editor.goto(origin)
    await editor.getByText('Create account').click()
    await editor.getByLabel('Display name').fill('Sam')
    await editor.getByLabel('Email').fill(email)
    await editor.getByLabel('Password').fill(password)
    await editor.getByRole('button', { name: 'Register' }).click()
    await expect(editor.getByRole('status')).toContainText('Registration request received')
    await editor.getByLabel('Email').fill(email)
    await editor.getByLabel('Password').fill(password)
    await editor.getByRole('button', { name: 'Log in' }).click()
    await editor.getByText('Log out').click()
    await editor.getByLabel('Email').fill(email)
    await editor.getByLabel('Password').fill(password)
    await editor.getByRole('button', { name: 'Log in' }).click()
    await expect(editor.getByText('Log out')).toBeVisible()
    await editor.getByRole('button', { name: 'Verify email' }).click()
    await editor.getByLabel('Verification code').fill((await mailbox(editor)).code)
    await editor.getByText('Confirm email').click()
    await expect(editor.getByRole('button', { name: 'Verify email' })).toHaveCount(0)
    await page.goto('/')
    const bytes = await upload(page, 'workflow.png')
    const link = page.url()
    await draw(page)
    await page.getByRole('textbox').fill('Update heading')
    await page.getByText('Save', { exact: true }).click()
    await expect(page.locator('li')).toHaveCount(1)
    await page.getByRole('button', { name: 'Share', exact: true }).click()
    await page.getByLabel('Registered email').fill(email)
    await page.getByLabel('New role').selectOption('editor')
    await page.getByText('Share document').click()
    await expect(page.getByText('Revoke')).toBeVisible()
    await page.getByText('Close', { exact: true }).click()
    await editor.goto(link)
    const chooser = editor.waitForEvent('filechooser')
    await editor.getByText('Upload New Version').click()
    await (await chooser).setFiles({ name: 'fixed.png', buffer: bytes, mimeType: 'image/png' })
    await editor.getByText('Confirm upload').click()
    await expect(editor.locator('.viewer h2')).toContainText('fixed.png')
    await editor.getByLabel('Version History').selectOption(new URL(link).searchParams.get('document')!)
    await editor.locator('summary').click()
    await editor.getByLabel('Reference version').selectOption({ label: 'Version 2' })
    for (const decision of ['Request changes', 'Accept']) {
      await editor.getByLabel('Reference version').selectOption({ label: 'Version 2' })
      await editor.getByRole('textbox', { name: 'Reply' }).fill('Updated')
      await editor.getByText('Submit correction').click()
      await expect(page.locator('li')).toContainText('Awaiting Review')
      await page.getByText(decision, { exact: true }).click()
      await expect(editor.locator('li')).toContainText(decision === 'Accept' ? 'Resolved' : 'Open')
    }
    await page.locator('summary').click()
    await page.getByRole('link', { name: 'Version 2 · Page 1' }).first().click()
    await expect(page.locator('.viewer h2')).toContainText('fixed.png')
    await page.getByRole('button', { name: 'Share', exact: true }).click()
    await page.getByLabel('Role for ' + email).selectOption('viewer')
    await expect(editor.getByText('Upload New Version')).toHaveCount(0)
    await expect(editor.locator('li')).toContainText('Resolved')
    await page.getByText('Revoke').click()
    await expect(editor.getByText('Document unavailable')).toBeVisible()
    await expect(editor.locator('canvas')).toHaveCount(0)
  } finally { await editor.close() }
})

test('presence tracks separate tabs and cursors follow the image crop', async ({ page, browser }) => {
  await page.goto('/')
  await upload(page, 'pointer.png')
  const url = page.url()
  const initial = await page.locator('.stage canvas, [data-page][aria-current] canvas').boundingBox()
  const peer = await browser.newPage()
  const tab = await page.context().newPage()
  const people = peer.locator('.reviewers span')
  const cursor = peer.locator('.remote-cursor')
  const beats: number[] = []
  peer.on('websocket', socket => {
    if (socket.url().endsWith('/live')) socket.on('framesent', frame => {
      if (JSON.parse(frame.payload.toString()).type === 'heartbeat') beats.push(Date.now())
    })
  })
  try {
    await invite(page, peer)
    await peer.goto(url)
    await expect(people).toHaveCount(2)
    const name = (await people.filter({ hasNotText: '(you)' }).innerText()).trim()
    await tab.goto(url)
    await expect(tab.locator('.reviewers span')).toHaveCount(2)
    await expect(people).toHaveCount(2)
    expect(await page.locator('.stage canvas, [data-page][aria-current] canvas').boundingBox()).toEqual(initial)
    await pointAt(page, .4, .6)
    await expectCursor(peer, 40, 60)
    await expect(cursor).toHaveText(name)
    await expect(tab.locator('.remote-cursor')).toHaveCount(0)
    await peer.getByRole('button', { name: 'Zoom in' }).click()
    await expectCursor(peer, 30, 70)
    await peer.setViewportSize({ width: 1130, height: 850 })
    await expectCursor(peer, 30, 70)
    await peer.getByText('Pan', { exact: true }).click()
    await pointAt(peer, .4, .6)
    await peer.mouse.down()
    await pointAt(peer, .6, .4)
    await peer.mouse.up()
    await expectCursor(peer, 50, 50)
    await pointAt(page, .05, .05)
    await expect(cursor).toHaveCount(0)
    await peer.getByText('Fit to view').click()
    await expectCursor(peer, 5, 5)
    await page.mouse.move(1, 1)
    await expect(cursor).toHaveCount(0, { timeout: 2000 })
    await page.getByRole('button', { name: 'Zoom in' }).click()
    await pointAt(page, .4, .6)
    await expectCursor(peer, 45, 55)
    await page.close()
    await expect(cursor).toHaveCount(0, { timeout: 2500 })
    await expect(people).toHaveCount(2)
    await pointAt(tab, .5, .5)
    await expectCursor(peer, 50, 50)
    await expect(cursor).toHaveCount(0, { timeout: 6500 })
    await expect.poll(() => beats.length, { timeout: 12000 }).toBeGreaterThan(0)
    await tab.close()
    await expect(people).toHaveCount(1, { timeout: 3000 })
  } finally {
    await tab.close()
    await peer.close()
  }
})

test('PDF pages, real worker preview and page-scoped collaboration', async ({ page, browser }) => {
  test.setTimeout(90000)
  const pageErrors: string[] = []
  page.on('pageerror', error => pageErrors.push(error.name))
  backend.stdin!.write('pdf\n')
  const bytes = Buffer.from((await lines.next()).value, 'base64')
  const peer = await browser.newPage()
  const pixel = (p: Page) => p.locator('[data-page][aria-current] canvas').evaluate(el =>
    [...(el as HTMLCanvasElement).getContext('2d')!.getImageData(120, 160, 1, 1).data])
  const number = (p: Page) => p.getByLabel('Page number')
  try {
    await page.goto('/')
    await page.locator('input[type=file]').setInputFiles({
      name: 'proof.pdf', mimeType: 'application/pdf', buffer: bytes,
    })
    await expect(number(page)).toHaveValue('1')
    await expect.poll(() => pixel(page)).toEqual([255, 0, 0, 255])
    const original = await downloaded(page, 'Download original')
    expect(original.bytes.equals(bytes)).toBe(true)
    const thumbnail = page.locator('.document[aria-current] img')
    await expect(thumbnail).toBeVisible({ timeout: 35000 })
    expect(await thumbnail.evaluate(el => {
      const c = document.createElement('canvas')
      const ctx = c.getContext('2d')!
      ctx.drawImage(el as HTMLImageElement, 0, 0)
      return [...ctx.getImageData(40, 50, 1, 1).data]
    })).toEqual([255, 0, 0, 255])
    await invite(page, peer)
    await peer.goto(page.url())
    await expect(page.locator('.reviewers span')).toHaveCount(2)
    await pointAt(page, .3, .65)
    await expectCursor(peer, 30, 65)
    // A pointer on the second page must be expressed in that page's coordinates,
    // even while the local sidebar still belongs to page one.
    const reader = page.locator('.pdf-scroll')
    await reader.evaluate(el => { el.scrollTop = el.clientHeight * .35 })
    await expect(reader.locator('canvas')).toHaveCount(2)
    await expect(number(page)).toHaveValue('1')
    await number(peer).selectOption('2')
    await expect(peer.locator('[data-page="2"] canvas')).toBeVisible()
    const second = (await reader.locator('[data-page="2"] canvas').boundingBox())!
    const remote = (await peer.locator('[data-page="2"] canvas').boundingBox())!
    await page.mouse.move(second.x + second.width / 2, second.y + remote.height * .15)
    await expectCursor(peer, 50, 15)
    await number(peer).selectOption('1')
    await reader.evaluate(el => { el.scrollTop = 0 })
    await page.getByText('Next', { exact: true }).click()
    await expect.poll(() => pixel(page)).toEqual([0, 0, 255, 255])
    await expect(peer.locator('.remote-cursor')).toHaveCount(0)
    await draw(page)
    await page.getByRole('textbox').fill('Only on page two')
    await page.getByText('Save', { exact: true }).click()
    await expect(page.locator('li')).toHaveCount(1)
    await expect(peer.locator('li')).toHaveCount(0)
    await expect(peer.locator('.reviewers span')).toHaveCount(2)
    await number(peer).selectOption('2')
    await expect(peer.locator('li')).toContainText('Only on page two')
    await page.getByRole('button', { name: 'Zoom in' }).click()
    await expect(page.locator('[data-page="2"] canvas')).toHaveAttribute('data-detail', 'sharp')
    await pointAt(page, .3, .7)
    await expectCursor(peer, 40, 60)
    await page.getByText('Delete', { exact: true }).click()
    await expect(peer.locator('li')).toHaveCount(0)
    await expect(page.locator('li')).toHaveCount(0)
    await page.getByText('Previous', { exact: true }).click()
    await expect(page.getByText('200%')).toBeVisible()
    await expect.poll(() => pixel(page)).toEqual([255, 0, 0, 255])
    await page.getByText('Fit width').click()
    await draw(page)
    await page.getByRole('textbox').fill('Page one')
    await page.getByText('Save', { exact: true }).click()
    await expect(page.locator('li')).toHaveCount(1)
    await number(peer).selectOption('1')
    await expect(peer.locator('li')).toContainText('Page one')
    await draw(peer)
    await peer.getByRole('textbox').fill('Live on page one')
    await peer.getByText('Save', { exact: true }).click()
    await expect(page.locator('li')).toHaveCount(2)
    const started = gate(), release = gate()
    await page.route('**/annotations?page=2', async route => {
      const result = await route.fetch()
      started.release()
      await release.wait
      await route.fulfill({ response: result })
    }, { times: 1 })
    await number(page).selectOption('2')
    await started.wait
    await number(page).selectOption('1')
    release.release()
    await expect(page.locator('li')).toHaveCount(2)
    await expect.poll(() => pixel(page)).toEqual([255, 0, 0, 255])
    await expect(page.locator('.document[aria-current]')).toContainText('Thumbnail ready')
    await number(page).selectOption('3')
    const surface = page.locator('[data-page][aria-current] canvas')
    await expect(surface).toHaveAttribute('data-detail', 'sharp')
    const box = (await surface.boundingBox())!
    const scroll = page.locator('.pdf-scroll')
    expect(box.width).toBeCloseTo(await scroll.evaluate(el => el.clientWidth), 0)
    // Text is 12 points on a 600-point-wide portrait page.
    const textHeight = () => surface.evaluate(el => {
      const c = el as HTMLCanvasElement
      const ctx = c.getContext('2d')!
      const data = ctx.getImageData(0, 0, c.width, c.height).data
      const rows = new Set<number>()
      for (let i = 0; i < data.length; i += 4)
        if (data[i] < 100) rows.add(Math.floor(i / 4 / c.width))
      return rows.size
    })
    const before = await textHeight()
    expect(before).toBeGreaterThan(10)
    await page.mouse.move(box.x + box.width * .25, box.y + box.width * .1)
    await page.keyboard.down('Control')
    await page.mouse.wheel(0, -2400)
    await page.keyboard.up('Control')
    await expect(page.getByText('500%')).toBeVisible()
    await expect(surface).toHaveAttribute('data-detail', 'sharp')
    expect(await textHeight()).toBeGreaterThan(before * 3)
    await draw(page)
    await page.getByRole('textbox').fill('Zoom anchor')
    const posted = page.waitForRequest(req => req.method() === 'POST' && req.url().endsWith('/annotations'))
    await page.getByText('Save', { exact: true }).click()
    const region = (await posted).postDataJSON()
    expect(region.page).toBe(3)
    expect(region.x).toBeCloseTo(.25)
    expect(region.width).toBeCloseTo(.1)
    expect(region.y).toBeCloseTo((.08 * box.width + .05 * box.height) / (box.width * 1.5))
    await page.getByText('Fit width', { exact: true }).click()
    await expect(page.locator('[data-page="3"][aria-current] canvas')).toBeVisible()
    await page.getByText('Pan', { exact: true }).click()
    await pointAt(page, .5, .8)
    await page.mouse.down()
    await pointAt(page, .5, .2)
    await page.mouse.up()
    await expect(surface).toHaveAttribute('data-detail', 'sharp')
    expect(await textHeight()).toBe(0)
    await page.getByText('Pan', { exact: true }).click()
    await page.getByText('Fit page', { exact: true }).click()
    await expect.poll(async () => {
      const rect = (await surface.boundingBox())!
      return rect.height / rect.width
    }).toBeCloseTo(1.5)
    const fixed = await page.locator('.reader-tools').boundingBox()
    await scroll.hover()
    await page.mouse.wheel(0, 1650)
    await expect.poll(async () => Number(await number(page).inputValue())).toBeGreaterThan(3)
    expect(await page.locator('.reader-tools').boundingBox()).toEqual(fixed)
    await number(page).selectOption('100')
    await expect(page.locator('[data-page="100"] canvas')).toHaveAttribute('data-detail', 'sharp')
    expect(await scroll.locator('canvas').count()).toBeLessThanOrEqual(3)
    await page.mouse.wheel(0, -1500)
    await expect.poll(async () => Number(await number(page).inputValue())).toBeLessThan(100)
    await page.getByText('Fit width').click()
    await page.getByText('Fullscreen', { exact: true }).click()
    await expect(page.locator('main:fullscreen')).toHaveCount(1)
    for (const panel of ['Documents', 'Annotations'])
      await page.getByRole('button', { name: panel, exact: true }).click()
    await expect(page.locator('aside')).toBeHidden()
    await expect(page.locator('nav')).toBeHidden()
    expect((await surface.boundingBox())!.width).toBeGreaterThan(box.width)
    await page.getByText('Exit fullscreen').click()
    await expect(page.locator('main:fullscreen')).toHaveCount(0)

    // Reproduce narrow or wide-font toolbars on every OS. Hold the page read so we
    // can inspect the otherwise short interval between two virtual page mounts.
    await page.addStyleTag({ content: '.reader-tools > div:last-child { width: 170px }' })
    await page.getByText('Fit page', { exact: true }).click()
    const originalButton = page.getByRole('button', { name: 'Download original' })
    const exportButton = page.getByRole('button', { name: 'Export PNG' })
    await expect(exportButton).toBeEnabled()
    expect((await exportButton.boundingBox())!.y).toBeGreaterThan((await originalButton.boundingBox())!.y)
    const height = await scroll.evaluate(el => el.clientHeight)
    const releaseLast = gate()
    await page.route('**/annotations?page=100', async route => {
      await releaseLast.wait
      await route.continue()
    }, { times: 1 })
    // Fit page derives every preceding page's height from this viewport. Check the
    // scroll offset too. A sharp tile alone would not catch a shifted viewport.
    let loadingTop: number
    try {
      await number(page).selectOption('100')
      await expect(page.locator('[data-page="100"]')).toContainText('Opening page')
      await expect(originalButton).toBeDisabled()
      await expect(exportButton).toBeDisabled()
      expect(await scroll.evaluate(el => el.clientHeight)).toBe(height)
      loadingTop = await scroll.evaluate(el => el.scrollTop)
    } finally {
      releaseLast.release()
    }
    await expect(page.locator('[data-page="100"][aria-current] canvas')).toHaveAttribute('data-detail', 'sharp')
    await expect(originalButton).toBeEnabled()
    await expect(exportButton).toBeEnabled()
    expect(await scroll.evaluate(el => el.clientHeight)).toBe(height)
    expect(await scroll.evaluate(el => el.scrollTop)).toBe(loadingTop)
    expect((await downloaded(page, 'Export PNG')).name).toBe('proof-page-100-annotated.png')
    expect(pageErrors).toEqual([])
  } finally {
    await peer.close()
  }
})

test('paged library keeps deep links and complete canvas discussions', async ({ page }) => {
  await page.goto('/')
  await upload(page, 'older.png')
  const link = page.url()
  const id = new URL(link).searchParams.get('document')
  const { csrf } = await (await page.request.get(api + '/auth/me')).json()
  for (const [i, comment] of ['First note', 'Second note'].entries()) {
    const result = await page.request.post(api + '/documents/' + id + '/annotations', {
      headers: { Origin: origin, 'X-Review-CSRF': csrf },
      data: { comment, x: i * .5, y: .2, width: .3, height: .3 },
    })
    expect(result.status()).toBe(201)
  }
  await upload(page, 'newer.png')
  // Exercise the real API and CORS headers at a small page size.
  await page.route(url => url.origin === api && (url.pathname === '/documents' ||
    url.pathname.endsWith('/annotations')), route => {
    const url = new URL(route.request().url())
    url.searchParams.set('limit', '1')
    return route.continue({ url: url.href })
  })
  await page.goto(link)
  await expect(page.locator('.viewer h2')).toContainText('older.png')
  await expect(page.locator('li')).toContainText(['First note', 'Second note'])
  await expect(page.locator('.document')).toHaveCount(1)
  await page.getByText('Load more documents').click()
  await expect(page.locator('.document')).toHaveCount(2)
  await expect(page.getByText('Load more documents')).toHaveCount(0)
})

test('keyboard review moves, resizes, cancels, saves and discusses a region', async ({ page }) => {
  await page.goto('/')
  await upload(page, 'keyboard.png')
  await page.getByLabel('Zoom in').press('Enter')
  const canvas = page.locator('canvas')
  await canvas.focus()
  await page.keyboard.press('Enter')
  await page.keyboard.press('Escape')
  await expect(page.getByLabel('New comment')).toHaveCount(0)
  await page.keyboard.press('Enter')
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('Shift+ArrowDown')
  await page.keyboard.press('Enter')
  const comment = page.getByLabel('New comment')
  await expect(comment).toBeFocused()
  await comment.fill('Keyboard region')
  await page.keyboard.press('Tab')
  await page.keyboard.press('Enter')
  const item = page.getByRole('listitem')
  await expect(item).toContainText('Keyboard region')
  await expect(canvas).toBeFocused()
  const id = new URL(page.url()).searchParams.get('document')
  const [note] = await (await page.request.get(api + '/documents/' + id + '/annotations')).json()
  expect(note.x).toBeGreaterThan(.425)
  expect(note.y).toBeCloseTo(.425, 5)
  expect(note.width).toBeCloseTo(.15, 5)
  expect(note.height).toBeGreaterThan(.15)
  await item.focus()
  await expect(page.locator('.selection-mask')).toBeVisible()
  await item.locator('summary').press('Enter')
  await page.keyboard.press('Tab')
  await expect(page.getByLabel('Reply')).toBeFocused()
  await page.keyboard.type('Ready for review')
  await page.getByText('Post reply').press('Enter')
  await expect(item.locator('article')).toContainText('Ready for review')
  await page.getByRole('button', { name: 'Resolve', exact: true }).press('Enter')
  await expect(item.getByText('Resolved', { exact: true })).toBeVisible()
  await item.getByText('Reopen').press('Enter')
  await expect(item.getByText('Open', { exact: true })).toBeVisible()
})
