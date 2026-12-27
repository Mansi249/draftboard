/** Mount the workspace only after checking the cookie-backed session with the API. */

import { useEffect, useRef, useState, type ReactNode } from 'react'
import * as api from '../api'
import type { Account } from '../types'

export default function AccountGate({ children }: {
  children: (account: Account, logout: () => void) => ReactNode
}) {
  const [user, setUser] = useState<Account | null>()
  const [notice, setNotice] = useState('')
  const [register, setRegister] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  function change(account: Account | null) {
    api.session(account)
    setUser(account)
  }

  useEffect(() => {
    let stopped = false
    let checking = false
    const end = () => change(null)
    async function check() {
      if (checking) return
      checking = true
      try {
        const profile = await api.currentUser()
        if (stopped) return
        setError('')
        if (profile.csrf !== user?.csrf || profile.email_verified !== user?.email_verified) change(profile)
      } catch (err) {
        if (!stopped) {
          if (err instanceof api.Unauthorized) end()
          else setError(api.message(err))
        }
      } finally { checking = false }
    }
    if (user === undefined) void check()
    // Polling catches server-side expiry even when no review socket is open.
    const timer = user ? window.setInterval(check, 5000) : undefined
    const refresh = () => void check()
    window.addEventListener('email-confirmed', refresh)
    // Storage events are cross-tab wake-ups only. Fetch the identity and CSRF token from the server.
    const sync = (event: StorageEvent) => { if (event.key === 'review.session') void check() }
    window.addEventListener('session-ended', end)
    window.addEventListener('storage', sync)
    return () => {
      stopped = true
      clearInterval(timer)
      window.removeEventListener('email-confirmed', refresh)
      window.removeEventListener('session-ended', end)
      window.removeEventListener('storage', sync)
    }
  }, [user])

  async function submit(form?: FormData) {
    setError('')
    setNotice('')
    setBusy(true)
    try {
      if (form) {
        const credentials = { email: String(form.get('email')), password: String(form.get('password')) }
        if (register) {
          const result = await api.register({ ...credentials, name: String(form.get('name')) })
          setNotice(result.message)
          setRegister(false)
          return
        }
        change(await api.authenticate(credentials))
      } else {
        await api.logout()
        change(null)
        setRegister(false)
      }
      try { localStorage.setItem('review.session', crypto.randomUUID()) } catch { /* polling still works */ }
    } catch (err) {
      if (!form && err instanceof api.Unauthorized) change(null)
      else setError(api.message(err))
    } finally { setBusy(false) }
  }

  if (user) return <>{error && <p role="alert" className="banner">{error}</p>}
    {children(user, () => void submit())}</>
  if (user === undefined) return <section className="account">{error || 'Checking session…'}
    {error && <button onClick={() => location.reload()}>Retry</button>}</section>
  return <section className="account">
    <h1><img src="/draftboard.svg" alt="" width="34" height="34" />DraftBoard</h1>
    <p className="tagline">Real-Time Collaborative Document Review Platform</p>
    {notice && <p role="status">{notice}</p>}
    <form key={String(register)} onSubmit={event => { event.preventDefault(); void submit(new FormData(event.currentTarget)) }}>
      {register && <label>Display name<input required maxLength={60} name="name" autoComplete="name" /></label>}
      <label>Email<input type="email" required name="email" maxLength={254} autoComplete="username" /></label>
      <label>Password<input type="password" required minLength={12} maxLength={256} name="password"
        autoComplete={register ? 'new-password' : 'current-password'} /></label>
      {register && <small>Use at least 12 characters.</small>}
      {error && <p role="alert">{error}</p>}
      <button disabled={busy}>{register ? 'Register' : 'Log in'}</button>
    </form>
    <button className="plain" disabled={busy} onClick={() => { setRegister(!register); setError(''); setNotice('') }}>
      {register ? 'Back to login' : 'Create account'}</button>
  </section>
}


export function VerifyEmail() {
  const dialog = useRef<HTMLDialogElement>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  return <>
    <button className="plain" onClick={() => dialog.current?.showModal()}>Verify email</button>
    <dialog ref={dialog} onClose={() => { dialog.current?.querySelector('form')?.reset(); setError('') }}>
      <h2>Verify email</h2>
      <p>Ask your local operator to send a code to your registered mailbox. Use it within 15 minutes to receive shared documents.</p>
      <form onSubmit={async event => {
        event.preventDefault()
        const form = event.currentTarget
        setBusy(true)
        try {
          await api.verifyEmail(String(new FormData(form).get('code')))
          dialog.current?.close()
          window.dispatchEvent(new Event('email-confirmed'))
        } catch (err) { setError(api.message(err)) }
        finally { setBusy(false) }
      }}>
        <label>Verification code<input required name="code" type="password" autoComplete="one-time-code" maxLength={128} /></label>
        {error && <p role="alert">{error}</p>}
        <button disabled={busy}>Confirm email</button>
        <button type="button" className="plain" onClick={() => dialog.current?.close()}>Cancel</button>
      </form>
    </dialog>
  </>
}
