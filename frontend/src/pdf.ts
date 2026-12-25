/** Own the PDF.js loading task and expose cancellable full-page and detail renders. */

import { getDocument, GlobalWorkerOptions } from 'pdfjs-dist'
import worker from 'pdfjs-dist/build/pdf.worker.min.mjs?url'

GlobalWorkerOptions.workerSrc = worker

export async function openPdf(original: Blob, signal: AbortSignal) {
  const data = new Uint8Array(await original.arrayBuffer())
  signal.throwIfAborted()
  const assets = import.meta.env.DEV ? '/node_modules/pdfjs-dist/' : '/pdfjs/'
  const loading = getDocument({
    data,
    cMapUrl: assets + 'cmaps/',
    standardFontDataUrl: assets + 'standard_fonts/',
    iccUrl: assets + 'iccs/',
    wasmUrl: assets + 'wasm/',
  })
  // Aborting a document releases its PDF.js resources even if page measurement is still in progress.
  const dispose = () => { void loading.destroy().catch(() => {}) }
  signal.addEventListener('abort', dispose, { once: true })
  let pdf: Awaited<typeof loading.promise>
  let ratios: number[]
  try {
    pdf = await loading.promise
    // Measure page boxes without allocating bitmaps.
    ratios = await Promise.all(Array.from({ length: pdf.numPages }, async (_, index) => {
      const page = await pdf.getPage(index + 1)
      const size = page.getViewport({ scale: 1 })
      return size.height / size.width
    }))
    signal.throwIfAborted()
  } catch (error) {
    signal.removeEventListener('abort', dispose)
    if (!signal.aborted) dispose()
    throw error
  }

  const renderPage = async (number: number, cancel: AbortSignal,
    crop?: { x: number; y: number; width: number; height: number; fullWidth: number }) => {
    const page = await pdf.getPage(number)
    cancel.throwIfAborted()
    const size = page.getViewport({ scale: 1 })
    // Bound the bitmap even when a PDF specifies an enormous media box.
    const scale = crop ? crop.fullWidth / size.width : Math.min(2, 4096 / Math.max(size.width, size.height))
    const viewport = page.getViewport({ scale })
    const canvas = document.createElement('canvas')
    canvas.width = crop?.width ?? Math.ceil(viewport.width)
    canvas.height = crop?.height ?? Math.ceil(viewport.height)
    // For a crop, translate the full-resolution viewport into a small canvas instead of allocating a zoomed full page.
    const render = page.render({ canvas, viewport,
      transform: crop ? [1, 0, 0, 1, -crop.x * viewport.width, -crop.y * viewport.height] : undefined })
    // Scrolling cancels this render alone. Other visible pages may still need the same document.
    const stop = () => render.cancel()
    cancel.addEventListener('abort', stop, { once: true })
    try {
      await render.promise
      cancel.throwIfAborted()
      return canvas
    } catch (error) {
      canvas.width = canvas.height = 0
      throw error
    } finally {
      cancel.removeEventListener('abort', stop)
      page.cleanup()
    }
  }
  return { ratios, render: renderPage }
}
