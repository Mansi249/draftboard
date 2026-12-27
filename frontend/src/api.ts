/** Keep session-aware API requests separate from direct, signed storage downloads. */

import type { Account, DiscussionChange, Member, Annotation, Draft, ReviewDocument } from './types'

const base = import.meta.env.VITE_API_URL ?? 'http://127.0.0.1:8000'

export function liveURL(id: string) {
  const url = new URL(base + '/documents/' + id + '/live', location.href)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url
}

export class Unauthorized extends Error {}
export class Missing extends Error {}
let token = ''
export function session(account: Account | null) { token = account?.csrf ?? '' }

async function request<T>(path: string, options: RequestInit = {}, prefix = '/documents', metadata?: (headers: Headers) => void): Promise<T> {
  const headers = new Headers(options.headers)
  // A late 401 from an old session must not sign out a newly authenticated account.
  const startedWith = token
  if (options.method) headers.set('X-Review-CSRF', startedWith || 'sign-in')
  const response = await fetch(base + prefix + path, { ...options, headers, credentials: 'include', cache: 'no-store' })
  if (response.status === 401 && prefix === '/documents' && token === startedWith) window.dispatchEvent(new Event('session-ended'))
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}))
    const message = typeof detail === 'string' ? detail : detail?.[0]?.msg
    if (response.status === 401) throw new Unauthorized(message)
    if (response.status === 404) throw new Missing(message)
    throw new Error(message ?? 'Request failed (' + response.status + ')')
  }
  metadata?.(response.headers)
  return response.status === 204 ? undefined as T : response.json()
}

export const currentUser = () => request<Account>('/me', {}, '/auth')
export const verifyEmail = (code: string) => request<Account>('/verify-email', {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code }),
}, '/auth')
export const logout = () => request<void>('/logout', { method: 'POST' }, '/auth')
export const register = (data: { email: string; password: string; name: string }) =>
  request<{ message: string }>('/register', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  }, '/auth')
export const authenticate = (data: { email: string; password: string }) =>
  request<Account>('/login', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  }, '/auth')
export const members = (id: string) => request<Member[]>('/' + id + '/collaborators')
export const share = (id: string, email: string, role: string) =>
  request<void>('/' + id + '/collaborators', {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, role }),
  })
export const revoke = (id: string, user: string) =>
  request<void>('/' + id + '/collaborators/' + user, { method: 'DELETE' })

async function batch<T>(path: string, signal: AbortSignal, cursor?: string) {
  const suffix = cursor ? (path.includes('?') ? '&' : '?') + 'after=' + encodeURIComponent(cursor) : ''
  let next: string | undefined
  const rows = await request<T[]>(path + suffix, { signal }, '/documents', headers => {
    next = headers.get('X-Next-Cursor') ?? undefined
  })
  return { rows, next }
}

// References can target any historical version. Likewise a partial page of
// rectangles would change marker numbers, filters and exports. Publish each
// complete snapshot together and cancel the whole traversal on navigation.
async function snapshot<T extends { id: string }>(path: string, signal: AbortSignal) {
  const all = new Map<string, T>()
  let cursor: string | undefined
  do {
    const { rows, next } = await batch<T>(path, signal, cursor)
    const before = all.size
    for (const row of rows) all.set(row.id, row)
    if (next && (next === cursor || all.size === before)) throw new Error('Pagination did not advance.')
    cursor = next
  } while (cursor)
  return [...all.values()]
}

export const documents = (signal: AbortSignal, cursor?: string) => batch<ReviewDocument>('', signal, cursor)

export const versions = (series: string, signal: AbortSignal) =>
  snapshot<ReviewDocument>('/' + series + '/versions', signal)

export function upload(file: File, series?: string, notes?: string, signal?: AbortSignal) {
  const body = new FormData()
  body.append('file', file)
  if (notes) body.append('notes', notes)
  return request<ReviewDocument>(series ? '/' + series + '/versions' : '', { method: 'POST', body, signal })
}

export const documentInfo = (id: string, signal: AbortSignal) =>
  request<ReviewDocument>('/' + id, { signal })

const pageQuery = (page: number) => page === 1 ? '' : '?page=' + page

export const annotations = (id: string, page: number, signal: AbortSignal) =>
  snapshot<Annotation>('/' + id + '/annotations' + pageQuery(page), signal)

export const createAnnotation = (id: string, page: number, draft: Draft) =>
  request<Annotation>('/' + id + '/annotations', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...draft, page }),
  })

export const deleteAnnotation = (id: string, page: number, note: string) =>
  request<void>('/' + id + '/annotations/' + note + pageQuery(page), { method: 'DELETE' })

export function updateThread(note: Annotation, change: DiscussionChange) {
  const reply = 'comment' in change
  const path = '/' + note.document_id + '/annotations/' + note.id + (reply ? '/replies' : '')
  return request<Annotation>(path + pageQuery(note.page), {
    method: reply ? 'POST' : 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(change),
  })
}

/** Ask the API for a fresh signature once on authorization failure, then surface persistent errors. */
export async function downloadFile(id: string, endpoint: string, signal: AbortSignal) {
  async function download() {
    const { url } = await request<{ url: string }>('/' + id + '/' + endpoint, { signal })
    return fetch(url, { signal, cache: 'no-store', credentials: 'omit' })
  }
  let response = await download()
  if (response.status === 401 || response.status === 403) response = await download()
  if (!response.ok) {
    const kind = endpoint === 'file-url' ? 'PDF' : 'Image'
    throw new Error(kind + ' download failed. Check storage and retry.')
  }

  return response.blob()
}

export async function openDocument(doc: ReviewDocument, signal: AbortSignal) {
  const pdf = doc.content_type === 'application/pdf'
  const original = await downloadFile(doc.id, pdf ? 'file-url' : 'image-url', signal)
  if (pdf) {
    const { openPdf } = await import('./pdf')
    return { original, ...await openPdf(original, signal) }
  }
  // The decoded image retains its pixels after the temporary blob URL is revoked.
  const src = URL.createObjectURL(original)
  try {
    const image = new Image()
    image.src = src
    await image.decode()
    return { original, ratios: undefined, render: async () => image }
  } finally {
    URL.revokeObjectURL(src)
  }
}

export function message(error: unknown) {
  if (error instanceof TypeError) return 'Connection failed. Check the local services and try again.'
  return error instanceof Error ? error.message : 'Something went wrong. Please try again.'
}
