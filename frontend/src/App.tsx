/** Own library navigation and drafts above the shorter-lived version and page views. */

import { useEffect, useRef, useState } from 'react'
import AccountGate, { VerifyEmail } from './components/Account'
import Sharing from './components/Sharing'
import { useDocuments } from './useDocuments'
import PdfPreview from './components/PdfPreview'
import DocumentReview, { ReviewContext } from './components/DocumentReview'
import type { Account, Draft } from './types'

export default function App() {
  return <AccountGate>{(user, logout) => <Workspace key={user.id} user={user} logout={logout} />}</AccountGate>
}

function Workspace({ user, logout }: { user: Account; logout: () => void }) {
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

  const { confirmation, revisionFile, setRevisionFile, picker, uploadTarget, chooseFile, upload,
    uploading, uploaded, error, setError, selection, active, doc, versions, latest, checking,
    refreshHistory, historyError, docs, loading, more, loadMore, reload, select } = useDocuments(user.email_verified)
  // Virtual pages unmount as they scroll away. Key drafts by version and page so remounting restores the right one.
  const [drafts, setDrafts] = useState<Record<string, Draft | null>>({})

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
      <button className="plain" disabled={uploading || loading} onClick={reload}>Reload list</button>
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
        {more && !loading && <button className="plain" onClick={loadMore}>Load more documents</button>}
      </nav>
      {doc ? <ReviewContext.Provider value={{ user, versions, page: selection.page, showComments: () => setComments(true) }}>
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
