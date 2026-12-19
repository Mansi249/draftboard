import { useEffect, useState } from 'react'
import * as api from '../api'
import type { Annotation, Draft, ReviewDocument } from '../types'
import ImageViewer from './ImageViewer'
import AnnotationList from './AnnotationList'

// A return to the same document must read after its in-flight write settles.
const writes = new Map<string, Promise<void>>()

type Props = {
  doc: ReviewDocument
  draft: Draft | null
  setDraft: (draft: Draft | null) => void
}

export default function DocumentReview({ doc, draft, setDraft }: Props) {
  const [image, setImage] = useState<HTMLImageElement>()
  const [notes, setNotes] = useState<Annotation[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [retry, setRetry] = useState(0)
  const id = doc.id

  useEffect(() => {
    const controller = new AbortController()
    const signal = controller.signal
    async function load() {
      try {
        const [bitmap, saved] = await Promise.all([
          api.loadImage(id, signal),
          Promise.resolve(writes.get(id)).then(() => api.annotations(id, signal)),
        ])
        if (signal.aborted) return
        setNotes(saved)
        setImage(bitmap)
      } catch (err) {
        if (!signal.aborted) setError(api.message(err))
      }
    }
    void load()
    return () => controller.abort()
  }, [id, retry])

  function write(action: string, operation: () => Promise<void>) {
    if (writes.has(id)) return
    setBusy(action)
    setError('')
    const task = operation().catch(err => setError(api.message(err))).finally(() => {
      writes.delete(id)
      setBusy('')
    })
    writes.set(id, task)
  }

  function save() {
    if (!draft || !draft.comment.trim()) return
    write('save', async () => {
      const note = await api.createAnnotation(id, draft)
      setNotes(list => [...list, note])
      setDraft(null)
    })
  }

  function remove(noteId: string) {
    write(noteId, async () => {
      await api.deleteAnnotation(id, noteId)
      setNotes(list => list.filter(note => note.id !== noteId))
    })
  }

  return <>
    <section className="viewer">
      <h2>{doc.original_filename}</h2>
      <div className="stage">
        {image ? <ImageViewer image={image} notes={notes} draft={draft}
          onDraw={rect => {
            setError(rect ? '' : 'Draw a region at least 6 pixels wide and tall.')
            if (rect) setDraft({ ...rect, comment: '' })
          }} /> : error ? <div>
            <p role="alert">{error}</p>
            <button onClick={() => { setError(''); setRetry(n => n + 1) }}>Retry</button>
          </div> : <p role="status">Opening image and annotations…</p>}
      </div>
      <footer><span>{image && (draft ? 'Add a comment to save this region.' : 'Drag to mark a region.')}</span>
        <span>{doc.width} × {doc.height} px</span></footer>
    </section>
    <aside>
      <h2>Annotations <span className="count">{notes.length}</span></h2>
      {image && <>
        {error && <p role="alert">{error}</p>}
        {draft && <form onSubmit={event => { event.preventDefault(); save() }}>
          <label>New comment<textarea autoFocus required rows={4} maxLength={2000}
            placeholder="What needs attention?" value={draft.comment} disabled={busy === 'save'}
            onChange={event => setDraft({ ...draft, comment: event.target.value })} /></label>
          <button disabled={!!busy || !draft.comment.trim()}>{busy === 'save' ? 'Saving…' : 'Save'}</button>
          <button type="button" className="plain" disabled={busy === 'save'}
            onClick={() => { setDraft(null); setError('') }}>Cancel</button>
        </form>}
        <AnnotationList notes={notes} busy={busy} remove={remove} />
      </>}
    </aside>
  </>
}
