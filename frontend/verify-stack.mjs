/** Run only against the dedicated loopback test stack. No account or file is reused. */
import { chromium, expect } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import assert from 'node:assert/strict'

const base = 'http://127.0.0.1:18089'
function compose(...args) {
  return execFileSync('docker', ['compose', '--env-file', '.env.verify', '-p', 'review9verify',
    '-f', 'compose.production.yaml', '-f', 'compose.verify.yaml', ...args],
    { cwd: new URL('../', import.meta.url), encoding: 'utf8', timeout: 120000 }).trim()
}
const python = (code, ...args) => compose('exec', '-T', 'api', 'python', '-c', code, ...args)
assert.equal(python("from config import settings as s;print(s.app_env,s.app_origin)"), 'test ' + base)
assert.equal(compose('port', 'web', '8080'), '127.0.0.1:18089')

const browser = await chromium.launch({ channel: process.env.PW_CHANNEL || 'msedge' })
async function register(name) {
  const page = await browser.newPage()
  const email = randomUUID() + '@test.example'
  const headers = { Origin: base, 'X-Review-CSRF': 'sign-in' }
  const password = randomUUID()
  const result = await page.request.post(base + '/api/auth/register', {
    headers, data: { name, email, password },
  })
  assert.equal(result.status(), 202)
  const login = await page.request.post(base + '/api/auth/login', { headers, data: { email, password } })
  assert.equal(login.status(), 200)
  const { id, csrf } = await login.json()
  return { page, email, id, headers: { ...headers, 'X-Review-CSRF': csrf } }
}

// Fixed-size closed loop. No retries, no request bodies, one already authenticated session.
async function measure(page, doc) {
  const cookie = (await page.context().cookies(base)).find(c => c.name === 'review_sid')
  const paths = ['/documents', '/documents/' + doc.series_id + '/versions',
    '/documents/' + doc.id + '/annotations', '/documents/' + doc.id + '/file-url']
  const samples = []
  let errors = 0
  await Promise.all(paths.map(async (_, client) => {
    for (let i = 0; i < 40; i++) {
      const start = performance.now()
      try {
        const response = await fetch(base + '/api' + paths[(client + i) % paths.length], {
          headers: { Cookie: cookie.name + '=' + cookie.value }, signal: AbortSignal.timeout(5000),
        })
        await response.arrayBuffer()
        if (response.status !== 200) errors++
      } catch { errors++ }
      samples.push(performance.now() - start)
    }
  }))
  samples.sort((a, b) => a - b)
  const ms = p => Number(samples[Math.ceil(p * samples.length) - 1].toFixed(2))
  console.log({ requests: samples.length, concurrency: 4, errors, p50: ms(.5), p95: ms(.95), p99: ms(.99) })
  assert.equal(errors, 0)
}

try {
  const owner = await register('Owner')
  const peer = await register('Peer')
  const { page } = owner
  // Bypass delivery alone. The actual verification endpoint consumes the one-use challenge.
  const code = python('import sys,auth,uuid;print(auth.issue_challenge(uuid.UUID(sys.argv[1])))', peer.id)
  assert.equal((await peer.page.request.post(base + '/api/auth/verify-email', {
    headers: peer.headers, data: { code },
  })).status(), 200)
  const bytes = Buffer.from(python("import pymupdf,base64;d=pymupdf.open();p=d.new_page();p.draw_rect(p.rect,fill=(1,0,0));d.new_page();print(base64.b64encode(d.tobytes()).decode())"), 'base64')
  await page.goto(base)
  const uploaded = page.waitForResponse(r => r.url().endsWith('/api/documents') && r.request().method() === 'POST')
  await page.locator('input[type=file]').setInputFiles({ name: 'check.pdf', mimeType: 'application/pdf', buffer: bytes })
  const response = await uploaded
  assert.equal(response.status(), 201)
  const doc = await response.json()
  const path = base + '/api/documents/' + doc.id
  assert.equal((await peer.page.request.get(path)).status(), 404)
  assert.equal((await page.request.put(base + '/api/documents/' + doc.series_id + '/collaborators', {
    headers: owner.headers, data: { email: peer.email, role: 'reviewer' },
  })).status(), 204)
  await expect(page.locator('.connection')).toHaveText('Live', { timeout: 20000 })
  await peer.page.goto(page.url())
  await expect(peer.page.locator('.connection')).toHaveText('Live', { timeout: 20000 })
  const surface = page.locator('[data-page="1"] canvas')
  await expect.poll(() => surface.evaluate(c => Array.from(c.getContext('2d').getImageData(30,30,1,1).data))).toEqual([255,0,0,255])
  await expect(page.locator('.document[aria-current] img')).toBeVisible({ timeout: 30000 })
  const event = new Promise(resolve => {
    // Observe the actual incoming frame so periodic reconciliation cannot pass as live delivery.
    peer.page.on('websocket', ws => ws.on('framereceived', frame => {
      if (JSON.parse(frame.payload).type === 'annotation.created') resolve()
    }))
  })
  await peer.page.reload()
  await expect(peer.page.locator('.connection')).toHaveText('Live', { timeout: 20000 })
  const note = await page.request.post(path + '/annotations', { headers: owner.headers,
    data: { x: .2, y: .2, width: .4, height: .2, comment: 'Check alignment' } })
  assert.equal(note.status(), 201)
  await Promise.race([event, new Promise((_, reject) => setTimeout(() => reject(Error('Missing event')), 8000).unref())])
  // Author and comment share a div. Assert the full text within the sole saved thread.
  const thread = peer.page.getByRole('listitem')
  await expect(thread).toHaveCount(1)
  await expect(thread).toBeVisible()
  await expect(thread).toContainText('Check alignment')
  console.log('Verified registration, sharing, PDF pixels, worker preview and live annotation')
  await measure(page, doc)
  if (process.argv.includes('--restart')) {
    await peer.page.close()
    await page.goto('about:blank')
    compose('restart', 'postgres', 'seaweedfs', 'redis', 'api', 'worker', 'web')
    await expect.poll(async () => {
      try { return (await fetch(base + '/api/ready')).status } catch { return 0 }
    }, { timeout: 90000 }).toEqual(200)
    assert.equal((await page.request.get(path)).status(), 200)
    assert.equal((await (await page.request.get(path + '/annotations')).json())[0].comment, 'Check alignment')
    const { url } = await (await page.request.get(path + '/file-url')).json()
    assert.ok(url.startsWith(base + '/objects/'))
    assert.equal((await fetch(url.split('?')[0])).status, 403)
    assert.ok(bytes.equals(Buffer.from(await (await fetch(url)).arrayBuffer())))
    console.log('Session, original bytes and annotation survived restart. Unsigned read denied.')
  }
} finally {
  await browser.close()
}
