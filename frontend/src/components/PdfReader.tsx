/** Lay out continuous pages, mount visible slices and route controls to the active page. */

import { useEffectEvent, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import type { View } from '../geometry'
import { DownloadButtons, type DownloadActions } from './ImageViewer'

export type Slot = {
  view: View
  actions?: (actions: DownloadActions | null) => void
  sidebar: HTMLDivElement | null
  activate: () => void
}

type Props = {
  initialPage: number
  ratios: number[]
  heading: ReactNode
  hideCursor: () => void
  children: (number: number, slot: Slot) => ReactNode
}

export default function PdfReader({ initialPage, ratios, heading, hideCursor, children }: Props) {
  const scroller = useRef<HTMLDivElement>(null)
  const [actions, setActions] = useState<DownloadActions | null>(null)
  const [sidebar, setSidebar] = useState<HTMLDivElement | null>(null)
  const [page, setPage] = useState(Number.isInteger(initialPage) && ratios[initialPage - 1] ? initialPage : 1)
  const [pan, setPan] = useState(false)
  const drag = useRef<{ x: number; y: number } | null>(null)
  const [size, setSize] = useState({ width: 0, height: 0 })
  const previousWidth = useRef(0)
  const jump = useRef<{ number: number; top: number } | null>(null)
  const [scroll, setScroll] = useState({ left: 0, top: 0 })
  const [mode, setMode] = useState<number | 'page'>(1)
  const anchor = useRef<{ index: number; x: number; y: number; dx: number; dy: number } | null>(null)

  // Only layout data exists for offscreen pages. All coordinates here are CSS pixels.
  let total = 0
  const pages = ratios.map((ratio, index) => {
    const width = mode === 'page' ? Math.min(size.width, size.height / ratio) : size.width * mode
    const height = width * ratio
    const box = { index, top: total, left: Math.max(0, (size.width - width) / 2), width, height }
    total += height + 14
    return box
  })

  function readPosition() {
    const el = scroller.current!
    const top = el.scrollTop
    setScroll({ top, left: el.scrollLeft })
    hideCursor()
    if (jump.current?.top === top) {
      setPage(jump.current.number)
      return
    }
    jump.current = null
    // Use a line inside the reader so a sliver of the previous page does not keep its sidebar active.
    const focus = top + el.clientHeight * .4
    const current = pages.find(p => p.top + p.height + 7 >= focus)
    setPage(top <= 1 ? 1 : top + el.clientHeight >= el.scrollHeight - 1 ? pages.length :
      (current?.index ?? pages.length - 1) + 1)
  }

  function navigate(number: number) {
    const el = scroller.current!
    el.scrollTop = pages[number - 1].top
    jump.current = { number, top: el.scrollTop }
    readPosition()
  }

  function zoom(next: number | 'page', dx = size.width / 2, dy = size.height / 2) {
    const el = scroller.current!
    jump.current = null
    const at = pages.find(p => p.top + p.height + 7 >= el.scrollTop + dy) ?? pages[page - 1]
    // Remember a page fraction and its screen offset. The layout effect restores that pairing after zoom.
    anchor.current = { index: at.index, x: (el.scrollLeft + dx - at.left) / at.width,
      y: (el.scrollTop + dy - at.top) / at.height, dx, dy }
    setMode(next === 'page' ? next : Math.min(5, Math.max(.25, next)))
  }

  function fitTo(next: 1 | 'page') {
    if (mode === next) return navigate(page)
    // Navigate using the new page offsets, never the previous zoom's scrollTop.
    jump.current = null
    anchor.current = { index: page - 1, x: 0, y: 0, dx: 0, dy: 0 }
    setMode(next)
  }

  const factor = pages[page - 1].width / (size.width || 1)
  useLayoutEffect(() => {
    const el = scroller.current!
    const measure = () => setSize({ width: el.clientWidth, height: el.clientHeight })
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    measure()
    return () => observer.disconnect()
  }, [])

  // Read the latest page boxes only on a layout change. Reacting to every
  // page change here would snap ordinary scrolling back to the page top.
  const restorePosition = useEffectEvent(() => {
    const el = scroller.current!
    if (!size.width) return
    const a = anchor.current
    if (a) {
      const p = pages[a.index]
      el.scrollLeft = p.left + p.width * a.x - a.dx
      el.scrollTop = p.top + p.height * a.y - a.dy
      anchor.current = null
    } else if (size.width !== previousWidth.current || mode === 'page') {
      el.scrollTop = pages[page - 1].top
    }
    previousWidth.current = size.width
    readPosition()
  })
  useLayoutEffect(() => { restorePosition() }, [mode, size])

  const onWheel = useEffectEvent((e: WheelEvent) => {
      if (!e.ctrlKey) return
      e.preventDefault()
      const rect = scroller.current!.getBoundingClientRect()
      zoom(factor * Math.exp(-e.deltaY * (e.deltaMode ? .032 : .002)), e.clientX - rect.left, e.clientY - rect.top)
  })
  useLayoutEffect(() => {
    const el = scroller.current!
    const wheel = (event: WheelEvent) => onWheel(event)
    el.addEventListener('wheel', wheel, { passive: false })
    return () => el.removeEventListener('wheel', wheel)
  }, [])

  return <>
    <section className="viewer pdf-viewer">
      {heading}
      <div className="tools reader-tools">
        <div>
          <button disabled={page === 1} onClick={() => navigate(page - 1)}>Previous</button>
          <label>Page <select aria-label="Page number" value={page} onChange={e => navigate(Number(e.target.value))}>
            {pages.map(p => <option key={p.index}>{p.index + 1}</option>)}
          </select> of {pages.length}</label>
          <button disabled={page === pages.length} onClick={() => navigate(page + 1)}>Next</button>
        </div>
        <div>
          <button aria-label="Zoom out" disabled={factor <= .25} onClick={() => zoom(factor / 2)}>−</button>
          <span>{Math.round(factor * 100)}%</span>
          <button aria-label="Zoom in" disabled={factor >= 5} onClick={() => zoom(factor * 2)}>+</button>
          <button aria-pressed={mode === 1} onClick={() => fitTo(1)}>Fit width</button>
          <button aria-pressed={mode === 'page'} onClick={() => fitTo('page')}>Fit page</button>
          <button aria-pressed={pan} onClick={() => setPan(!pan)}>Pan</button>
        </div>
        {/* Wrapped buttons change the available height. Removing them between page loads
            would resize every fit-to-page box and unmount the very page being rendered. */}
        <div><DownloadButtons actions={actions} /></div>
      </div>
      <div className="pdf-scroll" ref={scroller} tabIndex={0} aria-label="PDF pages"
        data-pan={pan} onScroll={readPosition}
        onPointerDownCapture={e => {
          if ((!pan && e.button !== 1) || !e.isPrimary) return
          const el = e.currentTarget
          e.preventDefault()
          e.stopPropagation()
          el.setPointerCapture(e.pointerId)
          drag.current = { x: el.scrollLeft + e.clientX, y: el.scrollTop + e.clientY }
        }}
        onPointerMove={e => {
          if (drag.current) e.currentTarget.scrollTo(drag.current.x - e.clientX, drag.current.y - e.clientY)
        }}
        onLostPointerCapture={() => { drag.current = null }}>
        <div style={{ position: 'relative', height: total - 14, width: Math.max(size.width, pages[0].width) }}>
          {pages.map(p => {
            // Intersect page and viewport before mounting any canvas or requesting annotations.
            const top = Math.max(scroll.top, p.top)
            const bottom = Math.min(scroll.top + size.height, p.top + p.height)
            if (bottom - top < 1 || !size.width) return null
            const height = bottom - top
            const width = Math.min(size.width, p.width)
            const left = Math.max(p.left, scroll.left)
            // Horizontal zoom is full width divided by visible width. The vertical multiplier gives the
            // corresponding height ratio when scrolling clips only part of a page.
            const view = { zoom: p.width / width, x: (left - p.left) / p.width,
              y: (top - p.top) / p.height, vertical: p.height / height * width / p.width }
            const active = page === p.index + 1
            return <div key={p.index} data-page={p.index + 1} aria-current={active ? 'page' : undefined}
              style={{ position: 'absolute', left, top, width, height }}>
              {children(p.index + 1, { view, actions: active ? setActions : undefined,
                sidebar: active ? sidebar : null, activate: () => setPage(p.index + 1) })}
            </div>
          })}
        </div>
      </div>
    </section>
    <div className="pdf-notes" ref={setSidebar} />
  </>
}
