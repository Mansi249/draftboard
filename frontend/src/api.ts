import type { Annotation, Draft, ReviewDocument } from './types'

const base = import.meta.env.VITE_API_URL ?? 'http://127.0.0.1:8000'

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(base + '/documents' + path, options)
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}))
    const message = typeof detail === 'string' ? detail : detail?.[0]?.msg
    throw new Error(message ?? 'Request failed (' + response.status + ')')
  }
  return response.status === 204 ? undefined as T : response.json()
}

export const documents = (signal: AbortSignal) => request<ReviewDocument[]>('', { signal })

export function upload(file: File) {
  const body = new FormData()
  body.append('file', file)
  return request<ReviewDocument>('', { method: 'POST', body })
}

export const annotations = (id: string, signal: AbortSignal) =>
  request<Annotation[]>('/' + id + '/annotations', { signal })

export const createAnnotation = (id: string, draft: Draft) =>
  request<Annotation>('/' + id + '/annotations', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(draft),
  })

export const deleteAnnotation = (id: string, note: string) =>
  request<void>('/' + id + '/annotations/' + note, { method: 'DELETE' })

export async function loadImage(id: string, signal: AbortSignal): Promise<HTMLImageElement> {
  async function download() {
    const { url } = await request<{ url: string }>('/' + id + '/image-url', { signal })
    return fetch(url, { signal, cache: 'no-store', credentials: 'omit' })
  }
  let response = await download()
  if (response.status === 401 || response.status === 403) response = await download()
  if (!response.ok) throw new Error('Image download failed. Check storage and retry.')

  // A successful CORS fetch yields a readable canvas. Keep the signed URL out of state.
  const src = URL.createObjectURL(await response.blob())
  try {
    const image = new Image()
    image.src = src
    await image.decode()
    return image
  } finally {
    URL.revokeObjectURL(src)
  }
}

export function message(error: unknown) {
  if (error instanceof TypeError) return 'Connection failed. Check the local services and try again.'
  return error instanceof Error ? error.message : 'Something went wrong. Please try again.'
}
