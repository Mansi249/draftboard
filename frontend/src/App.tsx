/** Own library navigation and drafts above the shorter-lived version and page views. */

import { useCallback, useEffect, useRef, useState } from 'react'
import AccountGate, { VerifyEmail } from './components/Account'
import Sharing from './components/Sharing'
import * as api from './api'
import PdfPreview from './components/PdfPreview'
import DocumentReview, { ReviewContext } from './components/DocumentReview'
import type { Account, Draft, ReviewDocument } from './types'

/** Read the logical series and optional pinned version from a shareable URL. */
function selectedId() {
  const params = new URL(location.href).searchParams
  return { series: params.get('document'), version: params.get('version'), page: Number(params.get('page')) || 1 }
}

export default function App() {
  return <AccountGate>{(user, logout) => <Workspace key={user.id} user={user} logout={logout} />}</AccountGate>
}

function Workspace({ user, logout }: { user: Account; logout: () => void }) {
  const confirmation = useRef<HTMLDialogElement>(null)
  const [revisionFile, setRevisionFile] = useState<File>()
  const workspace = useRef<HTMLElement>(null)
  const [full, setFull] = useState(false)
  const [library, setLibrary] = useState(true)
  const [comments, setComments] = useState(true)
  useEffect(() => {
    function changed() {
      setFull(document.fullscreenElement === workspace.current)
    }
    document.addEventListener('fullscreenchange', changed)
    return () => document.removeEventListener('fullscreenchange', changed)
  }, [])

  const picker = useRef<HTMLInputElement>(null)
  // An upload may finish after the user navigates away. Only its original navigation may select the result.
  const navigation = useRef(0)
  const uploadTarget = useRef<string | undefined>(undefined)
  const [selection, setSelection] = useState(selectedId)
  const active = selection.series
  const [doc, setDoc] = useState<ReviewDocument>()
  const [versions, setVersions] = useState<ReviewDocument[]>([])
  const [checking, setChecking] = useState(false)
  const [revision, setRevision] = useState(0)
  const refreshHistory = useCallback(() => setRevision(n => n + 1), [])
  const [historyError, setHistoryError] = useState('')
  const [docs, setDocs] = useState<ReviewDocument[]>([])
  const [loading, setLoading] = useState(true)
  const [refresh, setRefresh] = useState(0)
  const [uploading, setUploading] = useState(false)
  const [uploaded, setUploaded] = useState('')
  const [error, setError] = useState('')
  // Virtual pages unmount as they scroll away. Key drafts by version and page so remounting restores the right one.
  const [drafts, setDrafts] = useState<Record<string, Draft | null>>({})

  useEffect(() => {
    function restore() {
      navigation.current++
      setDoc(undefined)
      setVersions([])
      setSelection(selectedId())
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
  }, [refresh, user.email_verified])

  // An unpinned URL opens the latest once. Later snapshots only update the library.
  useEffect(() => {
    const { series, version } = selection
    setHistoryError('')
    if (!series) { setChecking(false); return }
    const controller = new AbortController()
    setChecking(true)
    api.versions(series, controller.signal).then(rows => {
      if (controller.signal.aborted) return
      setVersions(rows)
      const latest = rows[0]
      setDoc(current => {
        if (!current) return version ? rows.find(row => row.id === version) : latest
        return current.role === latest.role ? current : rows.find(row => row.id === current.id)
      })
      setDocs(list => list.map(item =>
        item.series_id === series && item.version_number <= latest.version_number && (item.id !== latest.id || item.role !== latest.role) ? latest : item))
    }).catch(err => {
      if (controller.signal.aborted) return
      if (err instanceof api.Missing) {
        setDoc(undefined)
        setVersions([])
        setDocs(list => list.filter(item => item.series_id !== series))
        confirmation.current?.close()
      }
      setHistoryError(api.message(err))
    }).finally(() => { if (!controller.signal.aborted) setChecking(false) })
    return () => controller.abort()
  }, [selection, revision, refresh, user.email_verified])

  function select(item: ReviewDocument | null, mode: 'latest' | 'pin' | 'uploaded' = 'latest') {
    const id = item?.series_id ?? null
    const version = mode === 'pin' ? item?.id ?? null : null
    setUploaded('')
    navigation.current++
    const url = new URL(location.href)
    if (id) url.searchParams.set('document', id)
    else url.searchParams.delete('document')
    url.searchParams.delete('page')
    if (version) url.searchParams.set('version', version)
    else url.searchParams.delete('version')
    if (url.href !== location.href) history.pushState(null, '', url)
    if (id !== active) setVersions([])
    // Inactive library entries can be stale. Resolve them against fresh history.
    setDoc(current => {
      if (mode === 'latest' && id !== active) return undefined
      return current && item?.id === current.id ? current : item ?? undefined
    })
    setSelection({ series: id, version, page: 1 })
  }

  async function upload(file: File, target?: string, notes?: string) {
    const start = navigation.current
    setUploaded('')
    setUploading(true)
    setError('')
    try {
      const saved = await api.upload(file, target, notes)
      setDocs(list => list.some(row => row.series_id === saved.series_id && row.version_number > saved.version_number)
        ? list : [saved, ...list.filter(row => row.series_id !== saved.series_id)])
      if (start === navigation.current) select(saved, 'uploaded')
      setUploaded(target ? 'Version ' + saved.version_number + ' uploaded.' : 'Document uploaded.')
    } catch (err) {
      setError(api.message(err))
    } finally {
      setUploading(false)
    }
  }

  const latest = versions[0]
  function chooseFile(series?: string) {
    uploadTarget.current = series
    picker.current?.click()
  }
  return <>
    <header>
      <h1><img src="/draftboard.svg" alt="" width="34" height="34" />DraftBoard</h1>
      <input hidden ref={picker} type="file" accept="image/png,image/jpeg,image/webp,application/pdf" onChange={event => {
        const file = event.target.files?.[0]
        event.target.value = ''
        if (!file) return
        if (uploadTarget.current) {
          setRevisionFile(file)
          confirmation.current?.showModal()
        } else void upload(file)
      }} />
      <p aria-live="polite">{uploaded}</p>
      <div className="profile" title={user.email}>{user.name} · {user.email}
        {!user.email_verified && <VerifyEmail />}
        <button className="plain" onClick={logout}>Log out</button>
      </div>
      <button onClick={() => chooseFile()} disabled={loading || uploading}>
        <span aria-hidden="true">＋ </span>{uploading ? 'Uploading…' : 'Upload image or PDF'}
      </button>
    </header>
    {error && <div className="banner" role="alert">{error}
      <button className="plain" disabled={uploading || loading} onClick={() => setRefresh(n => n + 1)}>Reload list</button>
    </div>}
    <main ref={workspace} data-library={!doc || library} data-comments={!doc || comments}>
      {doc && <div className="workspace-tools">
        <button aria-pressed={library} onClick={() => setLibrary(!library)}>Documents</button>
        <strong>Version {doc.version_number} · {doc.role}</strong>
        <Sharing key={doc.series_id} doc={doc} />
        {latest && latest.version_number > doc.version_number &&
          <button onClick={() => select(latest)}>Open newer version {latest.version_number}</button>}
        <button onClick={async () => {
          try {
            if (full) await document.exitFullscreen()
            else await workspace.current?.requestFullscreen()
          } catch { setError('Fullscreen is unavailable in this browser.') }
        }}>{full ? 'Exit fullscreen' : 'Fullscreen'}</button>
        <button aria-pressed={comments} onClick={() => setComments(!comments)}>Annotations</button>
      </div>}
      <dialog ref={confirmation} onClose={() => {
        confirmation.current?.querySelector('form')?.reset()
        setRevisionFile(undefined)
      }}>
        <form onSubmit={event => {
          event.preventDefault()
          const form = event.currentTarget
          const notes = String(new FormData(form).get('notes'))
          confirmation.current?.close()
          if (revisionFile && uploadTarget.current === active) void upload(revisionFile, active ?? undefined, notes)
        }}>
          <h2>Upload a new version?</h2>
          <p>{revisionFile?.name} will be added to {doc?.original_filename}. Previous versions stay available.</p>
          <label>Revision notes (optional)<textarea name="notes" maxLength={2000} /></label>
          <button>Confirm upload</button>
          <button type="button" className="plain" onClick={() => confirmation.current?.close()}>Cancel</button>
        </form>
      </dialog>
      <nav aria-label="Documents">
        <h2>Documents <span className="count">{docs.length}</span></h2>
        {historyError && <p role="alert">{historyError} <button className="plain" onClick={refreshHistory}>Retry history</button></p>}
        {doc && <div className="versions">
          <label>Version History
            <select value={doc.id} onChange={event => {
              const row = versions.find(item => item.id === event.target.value)
              if (row) select(row, 'pin')
            }}>
              {(versions.some(item => item.id === doc.id) ? versions : [doc, ...versions]).map(item =>
                <option key={item.id} value={item.id}>v{item.version_number} · {item.original_filename} · {new Date(item.created_at).toLocaleString()}</option>)}
            </select>
          </label>
          {doc.revision_notes && <p>{doc.revision_notes}</p>}
          {['owner', 'editor'].includes(doc.role) &&
            <button className="plain" onClick={() => chooseFile(doc.series_id)} disabled={loading || uploading}>Upload New Version</button>}
        </div>}
        {loading && <p role="status">Loading documents…</p>}
        {!loading && !docs.length && !error && <p>No documents yet.</p>}
        {['My Documents', 'Shared With Me'].map((section, index) => <div key={section}>
          <h3>{section}</h3>
          {docs.filter(item => (item.role === 'owner') === (index === 0)).map(item => <button key={item.id} className="document"
          aria-current={item.series_id === active ? 'page' : undefined} onClick={() => select(item)}>
          {item.content_type === 'application/pdf' && <PdfPreview doc={item} />}
          <b>{item.original_filename}</b>
          <small>{item.content_type === 'application/pdf'
            ? 'PDF · ' + item.page_count + (item.page_count === 1 ? ' page' : ' pages')
            : item.width + ' × ' + item.height + ' · ' + item.content_type.split('/')[1].toUpperCase()}
            {Object.keys(drafts).some(key => key.startsWith(item.id + ':') && drafts[key]) && ' · Draft'}</small>
        </button>)}
        </div>)}
      </nav>
      {doc ? <ReviewContext.Provider value={{ user, versions, page: selection.page }}>
        <DocumentReview key={doc.id + doc.role} doc={doc} drafts={drafts} refreshHistory={refreshHistory}
        setDraft={(key, draft) => setDrafts(all => ({ ...all, [key]: draft }))} /></ReviewContext.Provider>
      : <section className="welcome">
        <svg viewBox="0 0 96 80" aria-hidden="true">
          <rect x="12" y="13" width="61" height="51" rx="7" transform="rotate(-12 42 39)"/>
          <rect x="24" y="19" width="61" height="51" rx="7"/>
          <circle cx="66" cy="34" r="5"/><path d="m25 58 18-19 15 16 9-8 17 16"/>
        </svg>
        {loading || (active && checking) ? <h2>Opening workspace…</h2> : active ? <>
          <h2>Document unavailable</h2>
          <button className="plain" onClick={() => select(null)}>Back to library</button>
        </> : <>
          <h2>{docs.length ? 'Select a document' : 'Upload a document to begin'}</h2>
          <p>{docs.length ? 'Open a saved document to review its annotations.' : 'PNG, JPEG, WebP or PDF · Up to 10 MiB'}</p>
        </>}
      </section>}
    </main>
  </>
}
