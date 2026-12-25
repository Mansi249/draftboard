/** Share annotation painting between interactive viewing and independent PNG exports. */

import { pixels, type Rect } from './geometry'
import type { Annotation } from './types'

export function drawImage(ctx: CanvasRenderingContext2D, image: HTMLImageElement | HTMLCanvasElement,
  width: number, height: number, notes: Annotation[], draft: Rect | null, scale = 1, background = true) {
  const palette = getComputedStyle(document.documentElement)
  const wine = palette.getPropertyValue('--wine').trim()
  const ivory = palette.getPropertyValue('--ivory').trim()
  if (background) ctx.drawImage(image, 0, 0, width, height)

  function mark(rect: Rect, saved: boolean) {
    const r = pixels(rect, { width, height })
    ctx.fillStyle = wine + '18'
    ctx.fillRect(r.x, r.y, r.width, r.height)
    ctx.setLineDash(saved ? [] : [5, 3])
    // Two contrasting strokes stay readable on both light and dark photographs.
    ctx.lineWidth = 4 * scale
    ctx.strokeStyle = ivory
    ctx.strokeRect(r.x, r.y, r.width, r.height)
    ctx.lineWidth = 2 * scale
    ctx.strokeStyle = wine
    ctx.strokeRect(r.x, r.y, r.width, r.height)
  }

  notes.forEach(note => mark(note, true))
  if (draft) mark(draft, false)
  ctx.setLineDash([])
  const side = Math.min(24 * scale, width, height)
  ctx.font = 'bold ' + side * .56 + 'px sans-serif'
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  notes.forEach((note, index) => {
    const x = Math.min(note.x * width, width - side)
    const y = Math.min(note.y * height, height - side)
    ctx.strokeStyle = ivory
    ctx.lineWidth = 3 * scale
    ctx.strokeRect(x, y, side, side)
    ctx.fillStyle = wine
    ctx.fillRect(x, y, side, side)
    ctx.fillStyle = ivory
    ctx.fillText(String(index + 1), x + side / 2, y + side / 2, side * .9)
  })
}

/** Render saved notes on the uncropped source so viewport zoom and unsaved drafts never affect downloads. */
export async function annotatedPng(image: HTMLImageElement | HTMLCanvasElement, notes: Annotation[]) {
  const canvas = document.createElement('canvas')
  const width = canvas.width = image.width
  const height = canvas.height = image.height
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('Cannot create export canvas.')
  drawImage(ctx, image, width, height, notes, null, Math.max(1, Math.min(width, height) / 600))
  const blob = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve, 'image/png'))
  if (!blob) throw new Error('Cannot encode the full-size PNG.')
  return blob
}

export function download(blob: Blob, name: string) {
  const link = document.createElement('a')
  link.download = name
  link.href = URL.createObjectURL(blob)
  try {
    link.click()
  } finally {
    // Let the browser start reading the blob before releasing the URL.
    // Allow the browser to start consuming the download before releasing its URL.
    setTimeout(() => URL.revokeObjectURL(link.href), 30_000)
  }
}
