import { useEffect, useRef, useState } from 'react'
import * as api from './api'
import DocumentReview from './components/DocumentReview'
import type { Draft, ReviewDocument } from './types'

function selectedId() {
  return new URL(location.href).searchParams.get('document')
}

export default function App() {
  const picker = useRef<HTMLInputElement>(null)
  const navigation = useRef(0)
  const [active, setActive] = useState(selectedId)
  const [docs, setDocs] = useState<ReviewDocument[]>([])
  const [loading, setLoading] = useState(true)
  const [refresh, setRefresh] = useState(0)
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState('')
  const [drafts, setDrafts] = useState<Record<string, Draft | null>>({})

  useEffect(() => {
    function restore() {
      navigation.current++
      setActive(selectedId())
    }
    window.addEventListener('popstate', restore)
    return () => window.removeEventListener('popstate', restore)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    api.documents(controller.signal)
      .then(setDocs)
      .catch(err => { if (!controller.signal.aborted) setError(api.message(err)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [refresh])

  function select(id: string | null) {
    navigation.current++
    const url = new URL(location.href)
    if (id) url.searchParams.set('document', id)
    else url.searchParams.delete('document')
    if (id !== active) history.pushState(null, '', url)
    setActive(id)
  }

  async function upload(file: File) {
    const start = navigation.current
    setUploading(true)
    setError('')
    try {
      const doc = await api.upload(file)
      setDocs(list => [doc, ...list])
      if (start === navigation.current) select(doc.id)
    } catch (err) {
      setError(api.message(err))
    } finally {
      setUploading(false)
    }
  }

  const doc = docs.find(item => item.id === active)
  return <>
    <header>
      <h1><svg viewBox="0 0 32 32" aria-hidden="true"><rect x="3" y="9" width="20" height="19" rx="4"/>
        <rect x="9" y="4" width="20" height="19" rx="4"/><path d="m14 14 3 3 7-8"/></svg>Image review</h1>
      <input hidden ref={picker} type="file" accept="image/png,image/jpeg,image/webp" onChange={event => {
        const file = event.target.files?.[0]
        event.target.value = ''
        if (file) void upload(file)
      }} />
      <button onClick={() => picker.current?.click()} disabled={loading || uploading}>
        <span aria-hidden="true">＋ </span>{uploading ? 'Uploading…' : 'Upload image'}
      </button>
    </header>
    {error && <div className="banner" role="alert">{error}
      <button className="plain" disabled={uploading || loading} onClick={() => setRefresh(n => n + 1)}>Reload list</button>
    </div>}
    <main>
      <nav aria-label="Documents">
        <h2>Documents <span className="count">{docs.length}</span></h2>
        {loading && <p role="status">Loading documents…</p>}
        {!loading && !docs.length && !error && <p>No documents yet.</p>}
        {docs.map(item => <button key={item.id} className="document"
          aria-current={item.id === active ? 'page' : undefined} onClick={() => select(item.id)}>
          <b>{item.original_filename}</b>
          <small>{item.width} × {item.height} · {item.content_type.split('/')[1].toUpperCase()}
            {drafts[item.id] && ' · Draft'}</small>
        </button>)}
      </nav>
      {doc ? <DocumentReview key={doc.id} doc={doc} draft={drafts[doc.id] ?? null}
        setDraft={draft => setDrafts(all => ({ ...all, [doc.id]: draft }))} />
      : <section className="welcome">
        <svg viewBox="0 0 96 80" aria-hidden="true">
          <rect x="12" y="13" width="61" height="51" rx="7" transform="rotate(-12 42 39)"/>
          <rect x="24" y="19" width="61" height="51" rx="7"/>
          <circle cx="66" cy="34" r="5"/><path d="m25 58 18-19 15 16 9-8 17 16"/>
        </svg>
        {loading ? <h2>Opening workspace…</h2> : active ? <>
          <h2>Document unavailable</h2>
          <button className="plain" onClick={() => select(null)}>Back to library</button>
        </> : <>
          <h2>{docs.length ? 'Select a document' : 'Upload an image to begin'}</h2>
          <p>{docs.length ? 'Open a saved image to review its annotations.' : 'PNG, JPEG or WebP · Up to 10 MiB'}</p>
        </>}
      </section>}
    </main>
  </>
}
