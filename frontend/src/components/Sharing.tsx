/** Edit series grants. The API checks ownership again on each mutation. */

import { useEffect, useRef, useState } from 'react'
import * as api from '../api'
import type { Member, ReviewDocument } from '../types'

const roles = <><option value="viewer">Viewer</option><option value="reviewer">Reviewer</option>
  <option value="editor">Editor</option></>

export default function Sharing({ doc }: { doc: ReviewDocument }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [members, setMembers] = useState<Member[]>([])
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const id = doc.series_id
  const owner = doc.role === 'owner'
  // Close any open dialog when its target or the current user’s permissions change.
  useEffect(() => { dialog.current?.close() }, [id, doc.role])
  async function refresh(action?: () => Promise<void>) {
    setBusy(true)
    setMessage('')
    try {
      await action?.()
      setMembers(await api.members(id))
    } catch (err) { setMessage(api.message(err)) }
    finally { setBusy(false) }
  }
  return <>
    <button onClick={() => { dialog.current?.showModal(); void refresh() }}>{owner ? 'Share' : 'Collaborators'}</button>
    <dialog ref={dialog}>
      <h2>Collaborators</h2>
      {owner && <form onSubmit={event => {
        event.preventDefault()
        const form = event.currentTarget
        const data = new FormData(form)
        void refresh(async () => {
          await api.share(id, String(data.get('email')), String(data.get('role')))
          form.reset()
        })
      }}>
        <label>Registered email<input required type="email" name="email" /></label>
        <small>Recipients must verify their email first.</small>
        <select name="role" aria-label="New role">{roles}</select>
        <button disabled={busy}>Share document</button>
      </form>}
      {members.map(member => <div className="member" key={member.id}>
        <div>{member.name}{member.email && <><br/><small>{member.email}</small></>}</div>
        {owner && member.email && member.role !== 'owner' ? <>
          <select disabled={busy} aria-label={'Role for ' + member.email} value={member.role}
            onChange={event => { const role = event.target.value; void refresh(() => api.share(id, member.email!, role)) }}>
            {roles}
          </select>
          <button disabled={busy} onClick={() => void refresh(() => api.revoke(id, member.id))}>Revoke</button>
        </> : <b>{member.role}</b>}
      </div>)}
      <p role="status">{message}</p>
      <button onClick={async () => {
        try {
          await navigator.clipboard.writeText(location.origin + location.pathname + '?document=' + id)
          setMessage('Link copied. Sign-in and document access required.')
        } catch { setMessage('Clipboard unavailable. Copy the document address from your browser.') }
      }}>Copy link</button>
      <button onClick={() => dialog.current?.close()}>Close</button>
    </dialog>
  </>
}
