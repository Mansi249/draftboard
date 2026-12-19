import { useLayoutEffect, useRef, useState, type PointerEvent } from 'react'
import { point, rectangle, pixels, type Rect } from '../geometry'
import type { Annotation } from '../types'

type Props = {
  image: HTMLImageElement
  notes: Annotation[]
  draft: Rect | null
  onDraw: (rect: Rect | null) => void
}

export default function ImageViewer({ image, notes, draft, onDraw }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const drag = useRef<{ id: number; start: ReturnType<typeof point> } | null>(null)
  const [preview, setPreview] = useState<Rect | null>(null)

  useLayoutEffect(() => {
    const el = canvas.current!
    const ctx = el.getContext('2d')!
    let resolution: MediaQueryList
    function paint() {
      const { width, height } = el.getBoundingClientRect()
      if (!width || !height) return
      const ratio = window.devicePixelRatio || 1
      const w = Math.round(width * ratio)
      const h = Math.round(height * ratio)
      if (el.width !== w) el.width = w
      if (el.height !== h) el.height = h
      ctx.setTransform(w / width, 0, 0, h / height, 0, 0)
      ctx.clearRect(0, 0, width, height)
      ctx.drawImage(image, 0, 0, width, height)

      function mark(rect: Rect, number?: number) {
        const r = pixels(rect, { width, height })
        ctx.fillStyle = '#d589392b'
        ctx.fillRect(r.x, r.y, r.width, r.height)
        ctx.setLineDash(number ? [] : [5, 3])
        // A light outer edge keeps the rectangle visible on warm or dark images.
        ctx.lineWidth = 4
        ctx.strokeStyle = '#fffcf0'
        ctx.strokeRect(r.x, r.y, r.width, r.height)
        ctx.lineWidth = 2
        ctx.strokeStyle = '#864824'
        ctx.strokeRect(r.x, r.y, r.width, r.height)
        if (number) {
          const x = Math.max(0, Math.min(r.x, width - 24))
          const y = Math.max(0, Math.min(r.y, height - 24))
          ctx.fillStyle = '#864824'
          ctx.fillRect(x, y, 24, 24)
          ctx.fillStyle = 'white'
          ctx.font = 'bold 13px sans-serif'
          ctx.textAlign = 'center'
          ctx.fillText(String(number), x + 12, y + 17, 22)
        }
      }
      notes.forEach((note, i) => mark(note, i + 1))
      if (draft || preview) mark((draft ?? preview)!)
    }
    function watchResolution() {
      resolution = matchMedia('(resolution: ' + window.devicePixelRatio + 'dppx)')
      resolution.addEventListener('change', watchResolution, { once: true })
      paint()
    }
    watchResolution()
    const observer = new ResizeObserver(paint)
    observer.observe(el)
    return () => {
      observer.disconnect()
      resolution.removeEventListener('change', watchResolution)
    }
  }, [image, notes, preview, draft])

  function update(event: PointerEvent<HTMLCanvasElement>, finish: boolean) {
    const active = drag.current
    if (!active || active.id !== event.pointerId) return
    const box = event.currentTarget.getBoundingClientRect()
    const rect = rectangle(active.start, point(event.clientX, event.clientY, box), box)
    if (finish) {
      drag.current = null
      setPreview(null)
      onDraw(rect)
    } else setPreview(rect)
  }

  return <canvas ref={canvas} aria-label="Image annotation area"
    style={{ aspectRatio: image.naturalWidth + '/' + image.naturalHeight,
      width: 'min(100%, ' + 68 * image.naturalWidth / image.naturalHeight + 'vh)',
      cursor: draft ? 'default' : 'crosshair' }}
    onPointerDown={event => {
      if (draft || drag.current || event.button !== 0 || !event.isPrimary) return
      event.currentTarget.setPointerCapture(event.pointerId)
      drag.current = { id: event.pointerId,
        start: point(event.clientX, event.clientY, event.currentTarget.getBoundingClientRect()) }
    }}
    onPointerMove={event => update(event, false)}
    onPointerUp={event => update(event, true)}
    onLostPointerCapture={event => {
      if (drag.current?.id === event.pointerId) {
        drag.current = null
        setPreview(null)
      }
    }}
  />
}
