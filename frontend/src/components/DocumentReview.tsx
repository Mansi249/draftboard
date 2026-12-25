/** Own one source and live connection per version, with independent annotation snapshots per visible page. */

import { createContext, useContext, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import PdfReader, { type Slot } from './PdfReader'
import { fit } from '../geometry'
import { useLiveDocument } from '../useLiveDocument'
import * as api from '../api'
import type { Account, DiscussionChange, Annotation, Draft, ReviewDocument } from '../types'
import ImageViewer from './ImageViewer'
import AnnotationList from './AnnotationList'

// A return to the same document must read after its in-flight write settles.
const writes = new Map<string, Promise<void>>()

export const ReviewContext = createContext<{ user: Account; versions: ReviewDocument[]; page: number } | null>(null)

type Source = Awaited<ReturnType<typeof api.openDocument>>
type Props = {
  doc: ReviewDocument
  refreshHistory: () => void
  drafts: Record<string, Draft | null>
  setDraft: (key: string, draft: Draft | null) => void
}

export default function DocumentReview({ doc, drafts, setDraft, refreshHistory }: Props) {
  const [source, setSource] = useState<Source>()
  const page = 1
  const [view, setView] = useState(fit)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const context = useContext(ReviewContext)!
  const live = useLiveDocument(doc.id, !!source, page, context.user.id)
  useEffect(() => {
    if (live.historyRevision) refreshHistory()
  }, [live.historyRevision, refreshHistory])
  const key = doc.id + ':' + page

  useEffect(() => {
    const controller = new AbortController()
    api.openDocument(doc, controller.signal)
      .then(file => { if (!controller.signal.aborted) setSource(file) })
      .catch(err => { if (!controller.signal.aborted) setError(api.message(err)) })
    return () => controller.abort()
  }, [doc, retry])

  if (!source) return <section className="viewer">
    <h2>{doc.original_filename}</h2>
    <div className="stage">{error ? <div>
      <p role="alert">{error}</p>
      <button onClick={() => { setError(''); setRetry(n => n + 1) }}>Retry</button>
    </div> : <p role="status">Opening document…</p>}</div>
  </section>

  if (source.ratios) return <PdfReader initialPage={context.page} ratios={source.ratios} heading={<Heading doc={doc} live={live} />}
    hideCursor={() => live.move(null)}>
    {(number, slot) => {
      // Use the rendered page number even when the scroll position still gives the sidebar to a neighboring page.
      const pageKey = doc.id + ':' + number
      return <PageReview doc={doc} source={source} live={live} page={number} slot={slot}
        view={slot.view} setView={setView} draft={drafts[pageKey] ?? null}
        setDraft={draft => setDraft(pageKey, draft)} />
    }}
  </PdfReader>
  return <PageReview doc={doc} source={source} live={live} page={page}
    view={view} setView={setView} draft={drafts[key] ?? null}
    setDraft={draft => setDraft(key, draft)} />
}

function Heading({ doc, live, delayed = false }: {
  doc: ReviewDocument; live: ReturnType<typeof useLiveDocument>; delayed?: boolean
}) {
  const { status, reviewers } = live
  return <>
      <h2><span>{doc.original_filename}</span>
        <small className="connection" data-live={status === 'Live' && !delayed}
          aria-live="polite">{delayed && status === 'Live' ? 'Sync delayed' : status}</small>
      </h2>
      <div className="reviewers" aria-label="Online reviewers">
        {reviewers.map(person => <span key={person.key} style={{ color: person.color }}>
          {person.name}{person.self && ' (you)'}
        </span>)}
      </div>
  </>
}

type PageProps = {
  doc: ReviewDocument
  source: Source
  live: ReturnType<typeof useLiveDocument>
  page: number
  slot?: Slot
  view: typeof fit
  setView: React.Dispatch<React.SetStateAction<typeof fit>>
  draft: Draft | null
  setDraft: (draft: Draft | null) => void
}

/** Map a virtual page to its REST reads, writes and the shared sidebar when active. */
function PageReview({ doc, source, live, page, slot, view, setView, draft, setDraft }: PageProps) {
  const [asset, setImage] = useState<HTMLImageElement | HTMLCanvasElement>()
  const [feedback, setFeedback] = useState('')
  const [notes, setNotes] = useState<Annotation[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [retry, setRetry] = useState(0)
  const id = doc.id
  const revision = live.revisionFor(page)
  const cursors = live.cursorsFor(page)
  const move = (point: { x: number; y: number } | null) => live.move(point, page)
  const writeKey = id + ':' + page
  const [delayed, setDelayed] = useState(false)
  // A GET started before a mutation can finish after it. Compare this counter before replacing local state.
  const writeVersion = useRef(0)
  const loadedRevision = useRef(revision)

  useEffect(() => () => {
    if (asset instanceof HTMLCanvasElement) asset.width = asset.height = 0
  }, [asset])

  useEffect(() => {
    const controller = new AbortController()
    const signal = controller.signal
    async function load() {
      try {
        const [bitmap, saved] = await Promise.all([
          source.render(page, signal),
          Promise.resolve(writes.get(writeKey)).then(() => api.annotations(id, page, signal)),
        ])
        if (signal.aborted) return
        loadedRevision.current = revision
        setNotes(saved)
        setImage(bitmap)
      } catch (err) {
        if (!signal.aborted) setError(api.message(err))
      }
    }
    void load()
    return () => controller.abort()
  }, [id, page, source, retry, writeKey])

  useEffect(() => {
    // A newly mounted virtual page already fetched its current revision.
    if (!asset || busy || revision === loadedRevision.current) return
    const version = writeVersion.current
    const controller = new AbortController()
    // Coalesce bursts and discard snapshots overtaken by a local write or navigation.
    const timer = window.setTimeout(async () => {
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)])
        const saved = await api.annotations(id, page, signal)
        if (controller.signal.aborted || version !== writeVersion.current) return
        loadedRevision.current = revision
        setNotes(saved)
        setDelayed(false)
      } catch {
        if (!controller.signal.aborted) setDelayed(true)
      }
    }, 40)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [id, page, asset, revision, busy])

  function write(action: string, operation: () => Promise<void>) {
    if (writes.has(writeKey)) return
    writeVersion.current++
    // Reconcile after a write even if its HTTP acknowledgement was lost.
    loadedRevision.current = -1
    setFeedback('')
    setBusy(action)
    setError('')
    const task = operation().catch(err => setError(api.message(err))).finally(() => {
      writes.delete(writeKey)
      setBusy('')
    })
    writes.set(writeKey, task)
  }

  function save() {
    if (!draft || !draft.comment.trim()) return
    write('save', async () => {
      const note = await api.createAnnotation(id, page, draft)
      setNotes(list => list.some(item => item.id === note.id) ? list : [...list, note])
      setDraft(null)
      setFeedback('Annotation saved.')
    })
  }

  function discuss(note: Annotation, change: DiscussionChange, done?: () => void) {
    write('thread', async () => {
      const updated = await api.updateThread(note, change)
      setNotes(list => list.map(item => item.id === note.id ? updated : item))
      done?.()
    })
  }

  function remove(noteId: string) {
    write(noteId, async () => {
      await api.deleteAnnotation(id, page, noteId)
      setNotes(list => list.filter(note => note.id !== noteId))
      setFeedback('Annotation deleted.')
    })
  }

  const surface = asset ? <ImageViewer readOnly={doc.role === 'viewer'} image={asset} actions={slot?.actions} renderPage={doc.content_type === 'application/pdf' ? source.render : undefined} original={source.original} page={page} view={view} setView={setView} cursors={cursors} move={move} filename={doc.original_filename} notes={notes} draft={draft}
          onDraw={rect => {
            slot?.activate()
            setFeedback('')
            setError(rect ? '' : 'Draw a region at least 6 pixels wide and tall.')
            if (rect) setDraft({ ...rect, comment: '' })
          }} /> : <div className="stage">{error ? <div>
            <p role="alert">{error}</p>
            <button onClick={() => { setError(''); setRetry(n => n + 1) }}>Retry</button>
          </div> : <p role="status">Opening page and annotations…</p>}
      </div>
  const sidebar = <aside>
      <h2>Annotations <span className="count">{notes.length}</span></h2>
      {slot && delayed && <p>Sync delayed</p>}
      {asset && <>
        <p aria-live="polite">{feedback}</p>
        {error && <p role="alert">{error}</p>}
        {doc.role !== 'viewer' && draft && <form onSubmit={event => { event.preventDefault(); save() }}>
          <label>New comment<textarea autoFocus required rows={4} maxLength={2000}
            placeholder="What needs attention?" value={draft.comment} disabled={busy === 'save'}
            onChange={event => setDraft({ ...draft, comment: event.target.value })} /></label>
          <button disabled={!!busy || !draft.comment.trim()}>{busy === 'save' ? 'Saving…' : 'Save'}</button>
          <button type="button" className="plain" disabled={busy === 'save'}
            onClick={() => { setDraft(null); setError('') }}>Cancel</button>
        </form>}
        <AnnotationList doc={doc} notes={notes} busy={busy} remove={remove} discuss={discuss} />
      </>}
    </aside>
  if (slot) return <>
    {surface}
    {slot.sidebar && createPortal(sidebar, slot.sidebar)}
  </>
  return <>
    <section className="viewer">
      <Heading doc={doc} live={live} delayed={delayed} />
      {surface}
    </section>
    {sidebar}
  </>
}
