/** Track asynchronous preview status independently of whether the original is readable. */

import { useEffect, useState } from 'react'
import * as api from '../api'
import type { ReviewDocument } from '../types'

export default function PdfPreview({ doc }: { doc: ReviewDocument }) {
  const [preview, setPreview] = useState('')
  const [state, setState] = useState('Thumbnail queued')
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    let timer: number
    let src = ''
    async function check(status: string, tries: number) {
      try {
        if (status === 'pending' || status === 'processing') {
          setState(status === 'pending' ? 'Thumbnail queued' : 'Rendering thumbnail…')
          timer = window.setTimeout(async () => {
            try {
              const updated = await api.documentInfo(doc.id, signal)
              if (!signal.aborted) void check(updated.thumbnail_status, tries + 1)
            } catch {
              if (!signal.aborted) setState('Preview unavailable')
            }
          }, tries < 10 ? 1000 : 10000)
          return
        }
        if (status !== 'ready') return setState('Thumbnail failed')
        const blob = await api.downloadFile(doc.id, 'thumbnail-url', signal)
        if (signal.aborted) return
        src = URL.createObjectURL(blob)
        setPreview(src)
        setState('Thumbnail ready')
      } catch {
        if (!signal.aborted) setState('Preview unavailable')
      }
    }
    void check(doc.thumbnail_status, 0)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      if (src) URL.revokeObjectURL(src)
    }
  }, [doc.id, doc.thumbnail_status])
  return <>
    {preview && <img src={preview} alt="" onError={() => setState('Preview unavailable')} />}
    <small aria-live="polite">{state}</small>
  </>
}
