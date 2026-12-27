/** Present saved discussions and offer actions for the current role and thread state. */

import { useContext, useState } from 'react'
import type { Annotation, DiscussionChange, ReviewDocument } from '../types'
import { ReviewContext } from './DocumentReview'

type Props = {
  doc: ReviewDocument
  notes: Annotation[]
  remove: (id: string) => void
  highlight: (id?: string) => void
  busy: string
  discuss: (note: Annotation, change: DiscussionChange, done?: () => void) => void
}

function status(note: Annotation) {
  return note.resolved ? 'Resolved' : note.awaiting_review ? 'Awaiting Review' : 'Open'
}

export default function AnnotationList(props: Props) {
  const [filter, setFilter] = useState('All')
  if (!props.notes.length) return <p>No saved annotations yet.</p>
  // Number before filtering so the sidebar and canvas agree even when some threads are hidden.
  const visible = props.notes.map((note, index) => ({ note, number: index + 1 }))
    .filter(({ note }) => filter === 'All' || filter === status(note))
  return <>
    <select aria-label="Filter discussions" value={filter} onChange={event => setFilter(event.target.value)}>
      <option>All</option><option>Open</option><option>Awaiting Review</option><option>Resolved</option>
    </select>
    {!visible.length && <p>No {filter.toLowerCase()} discussions.</p>}
    <ol>
      {visible.map(({ note, number }) => <li key={note.id} tabIndex={0}
        aria-label={'Annotation ' + number + ', ' + status(note) + ', ' + note.comment}
        onFocus={() => props.highlight(note.id)} onBlur={() => props.highlight()}>
        <span>{number}</span>
        <div><small>{note.author?.name ?? 'Legacy annotation'}</small><br/>{note.comment}</div>
        <Thread {...props} note={note} />
      </li>)}
    </ol>
  </>
}

function Thread({ doc, note, remove, busy, discuss }: Props & { note: Annotation }) {
  const { user, versions } = useContext(ReviewContext)!
  const [value, setValue] = useState('')
  const [reference, setReference] = useState('')
  const [page, setPage] = useState('1')
  const target = versions.find(item => item.id === reference)
  const author = note.author?.id === user.id
  const owner = doc.role === 'owner'
  const review = owner || doc.role === 'reviewer'
  const write = doc.role !== 'viewer'
  const submit = (owner || author || doc.role === 'editor') && status(note) === 'Open'
  // Send the state the reviewer saw. The server compares it after locking the thread.
  const decide = (resolved: boolean) => discuss(note, {
    resolved, expected: note.resolved ? 'resolved' : note.awaiting_review ? 'awaiting' : 'open',
  })
  return <div className="thread">
    <small>{status(note)}</small>
    {review && (note.awaiting_review ? <>
      <button className="plain" disabled={!!busy} onClick={() => decide(true)}>Accept</button>
      <button className="plain" disabled={!!busy} onClick={() => decide(false)}>Request changes</button>
    </> : <button className="plain" disabled={!!busy} onClick={() => decide(!note.resolved)}>
      {note.resolved ? 'Reopen' : 'Resolve'}
    </button>)}
    {write && (owner || author) && !note.replies.length &&
      <button className="plain" disabled={!!busy} onClick={() => remove(note.id)}>
        {busy === note.id ? 'Deleting…' : 'Delete'}
      </button>}
    {(write || note.replies.length > 0) && <details>
      <summary>{note.replies.length ? 'Replies (' + note.replies.length + ')' : 'Reply'}</summary>
      {note.replies.map(reply => {
        const ref = versions.find(item => item.id === reply.reference_id)
        return <article key={reply.id}>
          <small>{reply.author?.name ?? 'Legacy reviewer ' + reply.reviewer_id?.slice(0, 5)} · {new Date(reply.created_at).toLocaleString()}</small>
          <div>{reply.comment}</div>
          {ref && <a href={'?document=' + doc.series_id + '&version=' + ref.id + '&page=' + reply.reference_page}>
            Version {ref.version_number} · Page {reply.reference_page}
          </a>}
        </article>
      })}
      {write && <form onSubmit={event => {
        event.preventDefault()
        const correction = (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'submit'
        if (value.trim()) discuss(note, {
          comment: value, submit: correction, reference_id: target?.id, reference_page: target ? Number(page) : undefined,
        }, () => { setValue(''); setReference(''); setPage('1') })
      }}>
        <textarea aria-label="Reply" placeholder="Write a reply" required maxLength={2000} rows={2}
          disabled={!!busy} value={value} onChange={event => setValue(event.target.value)} />
        <select aria-label="Reference version" disabled={!!busy} value={reference}
          onChange={event => { setReference(event.target.value); setPage('1') }}>
          <option value="">Reference a version…</option>
          {versions.map(item => <option key={item.id} value={item.id}>Version {item.version_number}</option>)}
        </select>
        {target && <label>Reference page<input type="number" min={1} max={target.page_count}
          value={page} required disabled={!!busy} onChange={event => setPage(event.target.value)} /></label>}
        <button disabled={!!busy || !value.trim()}>Post reply</button>
        {submit && <button value="submit" disabled={!!busy || !value.trim() || !target}>Submit correction</button>}
      </form>}
    </details>}
  </div>
}
