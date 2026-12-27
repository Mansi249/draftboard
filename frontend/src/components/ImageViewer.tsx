/** Draw an image or visible PDF region and its overlays in the same coordinate system. */

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type PointerEvent } from 'react'
import { keyboardRect, zoomAround, fit, imagePoint, point, rectangle, viewport, zoomAtCenter, viewPoint, type Point, type Rect } from '../geometry'
import { annotatedPng, download, drawImage } from '../render'
import type { Annotation } from '../types'
import type { RemoteCursor } from '../useLiveDocument'

export type DownloadActions = {
  exportImage: (annotated: boolean) => Promise<void>
  exporting: boolean
  feedback?: string
}

export function DownloadButtons({ actions }: { actions: DownloadActions | null }) {
  return <div>
    <button disabled={!actions || actions.exporting} onClick={() => actions?.exportImage(false)}>Download original</button>
    <button disabled={!actions || actions.exporting} onClick={() => actions?.exportImage(true)}>Export PNG</button>
    {actions?.feedback && <small aria-live="polite">{actions.feedback}</small>}
  </div>
}

type Props = {
  readOnly: boolean
  cursors: RemoteCursor[]
  move: (point: Point | null) => void
  image: HTMLImageElement | HTMLCanvasElement
  actions?: (actions: DownloadActions | null) => void
  renderPage?: (number: number, signal: AbortSignal, crop: {
    x: number; y: number; width: number; height: number; fullWidth: number
  }) => Promise<HTMLCanvasElement | HTMLImageElement>
  page: number
  view: typeof fit
  setView: React.Dispatch<React.SetStateAction<typeof fit>>
  original: Blob
  filename: string
  notes: Annotation[]
  selected?: Rect
  draft: Rect | null
  onDraw: (rect: Rect | null) => void
}

export default function ImageViewer({ readOnly, image, original, filename, notes, selected, draft, onDraw, cursors, move, page, view: saved, setView, renderPage, actions }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const drag = useRef<{ id: number; start: ReturnType<typeof point>; view: typeof fit; pan: boolean } | null>(null)
  const [keyboard, setKeyboard] = useState<Rect | null>(null)
  const [preview, setPreview] = useState<Rect | null>(null)
  const [pan, setPan] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [feedback, setFeedback] = useState('')
  const [size, setSize] = useState({ width: 1, height: 1, ratio: 1 })
  const [detail, setDetail] = useState<{ key: string; bitmap: HTMLCanvasElement | HTMLImageElement }>()
  const { width, height, ratio } = size
  const vertical = saved.vertical ?? 1
  const view = viewport(saved.zoom, saved.x, saved.y, vertical)
  const { zoom, x, y } = view
  const canPan = zoom > 1 || vertical > 1
  // Keep the backing buffer and PDF detail tile bounded on large high-DPI displays.
  const pixelScale = Math.min(ratio, Math.sqrt(16_777_216 / (width * height)), 8192 / Math.max(width, height))
  const w = Math.max(1, Math.round(width * pixelScale))
  const h = Math.max(1, Math.round(height * pixelScale))
  // A bitmap from the previous scroll position may finish late. Use it only for its exact crop and resolution.
  const tileKey = [page, w, h, x, y, zoom].join(':')
  const tile = detail?.key === tileKey ? detail.bitmap : undefined

  // Cancellation ends a render job. Release its result only after React detaches it.
  useEffect(() => () => {
    if (detail?.bitmap instanceof HTMLCanvasElement) detail.bitmap.width = detail.bitmap.height = 0
  }, [detail])

  useLayoutEffect(() => {
    const el = canvas.current!
    const measure = () => {
      const box = el.getBoundingClientRect()
      if (box.width && box.height) setSize(previous =>
        previous.width === box.width && previous.height === box.height && previous.ratio === devicePixelRatio
          ? previous : { width: box.width, height: box.height, ratio: devicePixelRatio })
    }
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    window.addEventListener('resize', measure)
    measure()
    return () => {
      observer.disconnect()
      window.removeEventListener('resize', measure)
    }
  }, [])

  useLayoutEffect(() => {
    if (!renderPage || w <= 1) return
    // Paint the cached page immediately. Refine only the visible region after a gesture.
    setDetail(undefined)
    const controller = new AbortController()
    const timer = window.setTimeout(async () => {
      try {
        const result = await renderPage(page, controller.signal, { x, y, width: w, height: h, fullWidth: w * zoom })
        if (!controller.signal.aborted) setDetail({ key: tileKey, bitmap: result })
        else if (result instanceof HTMLCanvasElement) result.width = result.height = 0
      } catch {
        if (!controller.signal.aborted) setFeedback('High-resolution rendering unavailable.')
      }
    }, 90)
    return () => {
      clearTimeout(timer)
      controller.abort()
    }
  }, [renderPage, page, w, h, x, y, zoom, tileKey])

  useLayoutEffect(() => {
    const el = canvas.current!
    const ctx = el.getContext('2d')!
    if (el.width !== w) el.width = w
    if (el.height !== h) el.height = h
    // Use the actual rounded backing dimensions. Raw devicePixelRatio would misalign overlays when capped.
    ctx.setTransform(w / width, 0, 0, h / height, 0, 0)
    ctx.clearRect(0, 0, width, height)
    if (tile) ctx.drawImage(tile, 0, 0, width, height)
    const fullHeight = height * zoom * vertical
    ctx.translate(-x * width * zoom, -y * fullHeight)
    drawImage(ctx, image, width * zoom, fullHeight, notes, draft ?? keyboard ?? preview, 1, !tile)
  }, [image, tile, notes, draft, keyboard, preview, x, y, zoom, vertical, width, height, w, h])

  function changeZoom(next: number) {
    if (drag.current) return
    setView(zoomAtCenter(view, Math.min(5, Math.max(1, next))))
    if (next <= 1) setPan(false)
  }

  useLayoutEffect(() => {
    const el = canvas.current!
    if (renderPage) return
    function wheel(event: WheelEvent) {
      event.preventDefault()
      if (drag.current) return
      const anchor = point(event.clientX, event.clientY, el.getBoundingClientRect())
      const delta = event.deltaY * (event.deltaMode === 0 ? 1 : 16)
      const factor = Math.exp(-delta * .002)
      setView(previous => {
        const crop = viewport(previous.zoom, previous.x, previous.y, vertical)
        return zoomAround(crop, Math.min(5, Math.max(1, previous.zoom * factor)), anchor)
      })
    }
    el.addEventListener('wheel', wheel, { passive: false })
    return () => el.removeEventListener('wheel', wheel)
  }, [setView, vertical, renderPage])

  function update(event: PointerEvent<HTMLCanvasElement>, finish: boolean) {
    const active = drag.current
    const box = event.currentTarget.getBoundingClientRect()
    const current = point(event.clientX, event.clientY, box)
    const inside = event.clientX >= box.left && event.clientX < box.right &&
      event.clientY >= box.top && event.clientY < box.bottom
    if (event.isPrimary) {
      const at = active?.pan ? imagePoint(active.start, active.view) : imagePoint(current, view)
      move(inside && !(finish && event.pointerType === 'touch') ? at : null)
    }
    if (!active || active.id !== event.pointerId) return
    if (finish) drag.current = null
    // Anchor the gesture in the original view. Reapplying each move to the last pan would accumulate drift.
    const start = imagePoint(active.start, active.view)
    if (active.pan) {
      setView(viewport(zoom, start.x - current.x / zoom, start.y - current.y / zoom / vertical, vertical))
      return
    }
    const rect = rectangle(start, imagePoint(current, view),
      { width: box.width * zoom, height: box.height * zoom * vertical })
    if (finish) {
      setPreview(null)
      onDraw(rect)
    } else setPreview(rect)
  }

  const exportImage = useCallback(async (annotated: boolean) => {
    setExporting(true)
    setFeedback('Preparing download…')
    try {
      const blob = annotated ? await annotatedPng(image, notes) : original
      if (!canvas.current) return
      download(blob, annotated ? filename.replace(/\.[^.]+$/, '') + (original.type === 'application/pdf' ? '-page-' + page : '') + '-annotated.png' : filename)
      setFeedback(annotated ? 'PNG download started · Saved annotations only.' : 'Original download started.')
    } catch {
      setFeedback('Export failed. Check available memory and try again.')
    } finally {
      setExporting(false)
    }
  }, [image, notes, original, filename, page])

  // Only the active page supplies handlers. Detach them before the old canvas is released.
  useLayoutEffect(() => {
    if (!actions) return
    actions({ exportImage, exporting, feedback })
    return () => actions(null)
  }, [actions, exportImage, exporting, feedback])
  return <>
    {!renderPage && <div className="tools">
      <div>
        <button aria-label="Zoom out" disabled={zoom === 1} onClick={() => changeZoom(zoom / 2)}>−</button>
        <span>{Math.round(zoom * 100)}%</span>
        <button aria-label="Zoom in" disabled={zoom === 5} onClick={() => changeZoom(zoom * 2)}>+</button>
        <button disabled={zoom === 1} onClick={() => { setView(fit); setPan(false) }}>Fit to view</button>
        <button disabled={!canPan} aria-pressed={pan && canPan} onClick={() => setPan(!pan)}>Pan</button>
      </div>
      <DownloadButtons actions={{ exportImage, exporting }} />
    </div>}
    <div className={renderPage ? 'pdf-region' : 'stage'}>
      <div className="image-frame" style={renderPage ? { width: '100%', height: '100%' } : {
        width: 'min(100%, calc(var(--viewer-height) * ' + image.width / image.height + '))',
        aspectRatio: image.width + '/' + image.height, maxHeight: 'var(--viewer-height)',
      }}>
        <canvas ref={canvas} aria-label="Image annotation area" id={'canvas-' + page}
          tabIndex={!readOnly && (!renderPage || actions) ? 0 : -1}
          aria-describedby={readOnly ? undefined : 'keys-' + page}
          onBlur={() => setKeyboard(null)}
          onKeyDown={event => {
            // Scope commands to the canvas. Text fields, native scrolling and
            // browser shortcuts retain their ordinary keyboard behavior.
            if (readOnly || draft || drag.current || event.ctrlKey || event.metaKey || event.altKey) return
            const key = event.key
            if (key === 'Enter' && !event.repeat) {
              event.preventDefault()
              if (keyboard) {
                onDraw(keyboard)
                setKeyboard(null)
              } else setKeyboard(keyboardRect(null, view, size))
            } else if (keyboard && key === 'Escape') {
              event.preventDefault()
              setKeyboard(null)
            } else if (keyboard && key.startsWith('Arrow')) {
              event.preventDefault()
              const dx = key === 'ArrowRight' ? 8 : key === 'ArrowLeft' ? -8 : 0
              const dy = key === 'ArrowDown' ? 8 : key === 'ArrowUp' ? -8 : 0
              setKeyboard(keyboardRect(keyboard, view, size, dx, dy, event.shiftKey))
            }
          }}
          data-detail={tile ? 'sharp' : undefined}
          style={{ position: 'absolute', inset: 0, width: '100%', height: '100%',
            cursor: pan && canPan ? 'grab' : draft || readOnly ? 'default' : 'crosshair' }}
          onPointerDown={event => {
            setKeyboard(null)
            const panning = canPan && (pan || event.button === 1)
            if (((readOnly || draft) && !panning) || drag.current || (!panning && event.button !== 0) || !event.isPrimary) return
            if (panning) event.preventDefault()
            // Keep receiving moves and release outside the canvas. Geometry clamps the final point to its bounds.
            event.currentTarget.setPointerCapture(event.pointerId)
            drag.current = { id: event.pointerId, view, pan: panning,
              start: point(event.clientX, event.clientY, event.currentTarget.getBoundingClientRect()) }
          }}
          onPointerLeave={() => move(null)}
          onPointerCancel={() => move(null)}
          onPointerMove={event => update(event, false)}
          onPointerUp={event => update(event, true)}
          onLostPointerCapture={event => {
            if (drag.current?.id === event.pointerId) {
              drag.current = null
              setPreview(null)
            }
          }}
        />
        {!readOnly && <span className="key-help" id={'keys-' + page}>
          Enter to start or confirm. Arrows move. Shift + arrows resize. Escape cancels.
        </span>}
        {selected && <div className="selection-mask"><div style={{
          left: (selected.x - x) * zoom * 100 + '%', top: (selected.y - y) * zoom * vertical * 100 + '%',
          width: selected.width * zoom * 100 + '%', height: selected.height * zoom * vertical * 100 + '%',
        }} /></div>}
        {cursors.map(cursor => {
          const at = viewPoint(cursor, view)
          return at && <div key={cursor.key} className="remote-cursor"
            style={{ left: at.x * 100 + '%', top: at.y * 100 + '%', color: cursor.color }}>
            <svg viewBox="0 0 18 21" aria-hidden="true"><path d="M1 1L16 12 9 13 4 19Z" /></svg>
            <span style={{ background: cursor.color, right: at.x > .5 ? 4 : undefined,
              left: at.x <= .5 ? 12 : undefined, top: at.y > .5 ? -24 : 14 }}>{cursor.name}</span>
          </div>
        })}
      </div>
    </div>
    {!renderPage && <><footer>
      <span>{pan && canPan ? 'Drag to pan. Turn Pan off to draw.' : readOnly ? 'Read only' : draft ? 'Add a comment to save this region.' :
        canPan ? 'Drag to mark a region. Middle-drag to pan.' : 'Drag to mark a region.'}</span>
      <span>{image.width} × {image.height} px</span>
    </footer>
    <p aria-live="polite">{feedback}</p></>}
  </>
}
