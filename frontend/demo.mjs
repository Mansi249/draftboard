/** Build synthetic documents in memory and review them through the same HTTP paths as the UI. */
import { chromium, expect } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { mkdir } from 'node:fs/promises'
import assert from 'node:assert/strict'

const root = new URL('../', import.meta.url)
const base = 'http://127.0.0.1:18190'
const compose = (...args) => execFileSync('docker', ['compose', '--env-file', '.env.demo',
  '-p', 'review10demo', '-f', 'compose.production.yaml', '-f', 'compose.verify.yaml', ...args],
  { cwd: root, encoding: 'utf8' }).trim()
const python = (code, ...args) => compose('exec', '-T', 'api', 'python', '-c', code, ...args)
assert.equal(compose('port', 'web', '8080'), '127.0.0.1:18190')
assert.equal(python('from config import settings as s;print(s.app_env,s.app_origin)'), 'test ' + base)

const run = randomUUID().slice(0, 6)
const interactive = process.argv.includes('--interactive')
const browser = await chromium.launch({ channel: process.env.PW_CHANNEL || (process.platform === 'win32' ? 'msedge' : 'chromium'), headless: !interactive })
const shots = new URL('docs/screenshots/', root)
await mkdir(shots, { recursive: true })

// The same registration path creates each account. Only one-use code delivery uses the test container.
async function account(name) {
  const page = await browser.newPage({ viewport: { width: 1500, height: 946 }, locale: 'en-US' })
  const email = name.toLowerCase() + '.' + run + '@studio.example'
  const headers = { Origin: base, 'X-Review-CSRF': 'sign-in' }
  async function api(method, path, options = {}) {
    const result = await page.request.fetch(base + '/api' + path, { method, headers, ...options })
    assert.ok(result.ok(), method + ' ' + path + ' returned ' + result.status())
    if (result.status() !== 204) return result.json()
  }
  const password = randomUUID()
  await api('POST', '/auth/register', { data: { email, name, password } })
  const user = await api('POST', '/auth/login', { data: { email, password } })
  headers['X-Review-CSRF'] = user.csrf
  const code = python('import sys,auth,uuid;print(auth.issue_challenge(uuid.UUID(sys.argv[1])))', user.id)
  await api('POST', '/auth/verify-email', { data: { code } })
  return { page, email, api }
}

// Fixed page boxes make the annotated regions reproducible across browser sizes.
function sheet(revised, second = false) {
  const bars = [102, 158, 128, 192, 238, 211]
  return `<section><header>FIELDWORK &nbsp; / &nbsp; VISITOR RESEARCH <span>0${second ? 2 : 1} &nbsp; / &nbsp; 02</span></header>
    <h1>${second ? 'Along the ridge' : 'Trail use by season'}</h1>
    <p>${second ? 'North loop · elevation profile' : 'North loop · ' + (revised ? 'visits per month' : 'visits')}</p>
    <svg viewBox="0 0 840 310">
    ${[40,100,160,220,280].map(y => `<path d="M0 ${y}H840" stroke="#c5cdc7"/>`).join('')}
    ${second ? '<path d="M0 250L110 141 153 171 286 59 391 206 540 81 622 120 741 26 840 150V280H0Z" fill="#22635e"/>' :
      bars.map((h,i) => `<rect x="${i*140+25}" y="${280-h}" width="90" height="${h}" fill="${i===4?'#d87842':'#236560'}"/>
      <text x="${i*140+70}" y="${267-h}">${h*10}</text><text x="${i*140+70}" y="305">${['APR','MAY','JUN','JUL','AUG','SEP'][i]}</text>`).join('')}
    </svg><footer>${second ? 'Elevation in metres' : 'Peak traffic in August'} <span>FIELD NOTES &nbsp; / &nbsp; 2026</span></footer></section>`
}

async function files() {
  const page = await browser.newPage({ viewport: { width: 960, height: 640 } })
  const css = `<style>*{box-sizing:border-box}body{margin:0;font:20px Arial;color:#183d39}
  section{padding:42px 60px;background:#f7f4ea;height:640px;width:960px;break-after:page}
  header,footer{letter-spacing:2px;font:bold 15px Arial}span{float:right}
  h1{font: bold 62px Georgia;margin:30px 0 4px}p{margin:0;color:#536d69}
  svg{margin:18px 0 26px}text{font:bold 17px Arial;text-anchor:middle;fill:#183d39}
  footer{border-top:1px solid #80948d;padding-top:16px}</style>`
  async function report(revised) {
    await page.setContent(css + sheet(revised) + sheet(revised, true))
    return page.pdf({ width: '960px', height: '640px', printBackground: true })
  }
  const first = await report(false)
  const next = await report(true)
  await page.setContent(css + sheet(true,true))
  const image = await page.screenshot()
  await page.close()
  return { first, next, image }
}

try {
  const { first, next, image } = await files()
  const owner = await account('Mira')
  const peer = await account('Rowan')
  const upload = (name, buffer, series) => owner.api('POST', series ? '/documents/' + series + '/versions' : '/documents',
    { multipart: { file: { name, mimeType: name.endsWith('.pdf') ? 'application/pdf' : 'image/png', buffer },
      ...(series ? { notes: 'Clarified the monthly visitor count.' } : {}) } })
  const profile = await upload('Ridge profile.png', image)
  const original = await upload('Trail report.pdf', first)
  const series = '/documents/' + original.series_id
  await owner.api('PUT', series + '/collaborators', { data: { email: peer.email, role: 'reviewer' } })
  const thread = '/documents/' + original.id + '/annotations'
  const note = (path, comment, x, y, width, height) => peer.api('POST', path, { data: { comment, x, y, width, height, page: 1 } })
  const units = await note(thread, 'Are these monthly visits or unique hikers?', .052, .254, .34, .065)
  const peak = await note(thread, 'Can we explain the August peak?', .66, .375, .113, .43)
  await note(thread, 'Add the trail counter as a source.', .05, .855, .33, .075)
  const revision = await upload('Trail report revised.pdf', next, original.series_id)
  const reply = (id, comment) => owner.api('POST', thread + '/' + id + '/replies',
    { data: { comment, submit: true, reference_id: revision.id, reference_page: 1 } })
  await reply(units.id, 'Updated the subtitle to visits per month.')
  await peer.api('PATCH', thread + '/' + units.id, { data: { expected: 'awaiting', resolved: true } })
  await reply(peak.id, 'The footer highlights August. Is that enough context?')
  await owner.api('POST', '/documents/' + profile.id + '/annotations', {
    data: { page: 1, x: .79, y: .35, width: .098, height: .144, comment: 'Label the summit elevation here.' } })
  for (const doc of [original, revision]) {
    await expect.poll(async () => (await owner.api('GET', '/documents/' + doc.id)).thumbnail_status,
      { timeout: 30000 }).toBe('ready')
  }
  const link = doc => base + '/?document=' + doc.series_id + '&version=' + doc.id
  const page = peer.page
  const open = async (p, doc) => {
    await p.goto(link(doc))
    await expect(p.locator('.connection')).toHaveText('Live', { timeout: 20000 })
    await expect(p.locator('canvas').first()).toBeVisible()
  }
  const capture = async (p, name) => {
    await p.screenshot({ path: fileURLToPath(new URL(name + '.png', shots)), animations: 'disabled' })
  }
  await open(owner.page, original)
  await open(page, original)
  await expect(page.getByRole('listitem')).toHaveCount(3)
  await page.locator('summary').first().click()
  await expect(page.locator('details[open]').getByRole('link', { name: 'Version 2 · Page 1' })).toBeVisible()
  await owner.page.locator('canvas').first().hover({ position: { x: 345, y: 175 } })
  // The anchor has no dimensions. The absolutely positioned arrow and label do.
  await expect(page.locator('.remote-cursor svg')).toBeVisible()
  await expect(page.locator('.remote-cursor span')).toHaveText('Mira')
  await capture(page, 'discussion')
  await open(owner.page, profile)
  await expect(owner.page.getByText(/Label the summit/)).toBeVisible()
  await capture(owner.page, 'image')
  await open(owner.page, original)
  await expect(owner.page.getByRole('listitem')).toHaveCount(3)
  await page.getByLabel('Filter discussions').selectOption('Awaiting Review')
  await page.locator('summary').click()
  await expect(page.getByRole('button', { name: 'Accept' })).toBeVisible()
  await capture(page, 'decision')
  console.log('Verified demo documents, revision, thumbnails, discussions, decision and remote cursor.')
  if (interactive) {
    console.log('Review in the two browser windows. Press Enter here to close both sessions.')
    await new Promise(resolve => process.stdin.once('data', resolve))
  }
} finally {
  await browser.close()
}
