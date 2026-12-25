/** Translate transient socket messages into cursors, presence and invalidations of saved data. */

import { useEffect, useRef, useState } from 'react'
import type { Point } from './geometry'
import { liveURL } from './api'

type Members = Record<string, string>
type Pointer = Point & { seen: number; page: number }
export type RemoteCursor = Point & { key: string; name: string; color: string }
const empty = () => {}

// Each mounted review owns one socket. Page updates and version history use separate counters.
export function useLiveDocument(id: string, enabled: boolean, page: number, me: string) {
  const [status, setStatus] = useState('Connecting…')
  const [revision, setRevision] = useState(0)
  const [pages, setPages] = useState<Record<number, number>>({})
  const [historyRevision, setHistoryRevision] = useState(0)
  const [names, setNames] = useState<Members>({})
  const [members, setMembers] = useState<Members>({})
  const [locations, setLocations] = useState<Map<string, Pointer>>(new Map())
  const send = useRef<(point: (Point & { page: number }) | null) => void>(empty)

  useEffect(() => {
    if (!enabled) return
    let stopped = false
    let socket: WebSocket
    let retry: number
    let watchdog: number
    let delay = 500
    let pending: number | undefined
    let latest: (Point & { page: number }) | null = null
    // Keep connection IDs separate from account IDs. Closing a tab must only remove its own pointer.
    const positions = new Map<string, Pointer>()
    let known: Members = {}
    const refresh = () => {
      setRevision(n => n + 1)
      setHistoryRevision(n => n + 1)
    }

    function connect() {
      // Capture this attempt so callbacks can distinguish a superseded socket after reconnecting.
      const current = socket = new WebSocket(liveURL(id))
      const transmit = (data: object) => {
        if (!stopped && current.readyState === WebSocket.OPEN) current.send(JSON.stringify(data))
      }
      const alive = () => {
        window.clearTimeout(watchdog)
        watchdog = window.setTimeout(() => current.close(), 20_000)
      }
      alive()
      current.onmessage = event => {
        if (stopped || socket !== current) return
        const message = JSON.parse(event.data)
        if (message.document_id !== id) return
        alive()
        if (message.type === 'ready') {
          transmit({ type: 'join' })
          send.current = point => {
            if (!point) {
              window.clearTimeout(pending)
              pending = undefined
              if (latest) transmit({ type: 'cursor.hide' })
            } else if (pending === undefined) {
              // Send the latest position in the interval instead of queuing every pointer event.
              pending = window.setTimeout(() => {
                pending = undefined
                if (latest) transmit({ type: 'cursor', ...latest })
              }, 67)
            }
            latest = point
          }
          delay = 500
          setStatus('Live')
          refresh()
        } else if (message.type === 'version.ready') {
          setHistoryRevision(n => n + 1)
        } else if (message.type.startsWith('annotation.')) {
          const target = message.page ?? 1
          setPages(prev => ({ ...prev, [target]: (prev[target] ?? 0) + 1 }))
        } else if (message.type === 'presence' || message.type === 'heartbeat') {
          if (message.type === 'heartbeat') transmit({ type: 'heartbeat' })
          if (Object.keys(known).length === Object.keys(message.members).length &&
              Object.keys(known).every(key => known[key] === message.members[key])) return
          known = message.members
          setMembers(known)
          setNames(message.names)
          for (const key of positions.keys()) {
            if (!message.members[key]) positions.delete(key)
          }
          setLocations(new Map(positions))
        } else if (message.type === 'cursor' || message.type === 'cursor.hide') {
          if (known[message.connection] === me) return
          if (message.type === 'cursor.hide') positions.delete(message.connection)
          else positions.set(message.connection, { x: message.x, y: message.y, page: message.page, seen: performance.now() })
          setLocations(new Map(positions))
        }
      }
      current.onclose = event => {
        if (stopped || socket !== current) return
        window.clearTimeout(watchdog)
        window.clearTimeout(pending)
        latest = null
        pending = undefined
        send.current = empty
        if (event.code === 4403 || event.code === 1006) refresh()
        positions.clear()
        known = {}
        setMembers(known)
        setLocations(new Map())
        setStatus('Reconnecting…')
        retry = window.setTimeout(connect, delay)
        delay = Math.min(delay * 2, 8_000)
      }
    }
    connect()
    const expire = window.setInterval(() => {
      const before = positions.size
      for (const [key, value] of positions) {
        if (performance.now() - value.seen > 4000) positions.delete(key)
      }
      if (before !== positions.size) setLocations(new Map(positions))
    }, 500)
    // Also repairs a failed PUBLISH when the subscription itself stayed connected.
    const check = window.setInterval(refresh, 20_000)
    window.addEventListener('online', refresh)
    return () => {
      stopped = true
      send.current = empty
      window.clearTimeout(pending)
      window.clearInterval(expire)
      window.clearInterval(check)
      window.clearTimeout(retry)
      window.clearTimeout(watchdog)
      window.removeEventListener('online', refresh)
      socket.close()
    }
  // Page changes reuse the version subscription. A different account or version must tear it down.
  }, [id, enabled, me])

  const reviewers = [...new Set(Object.values(members))].sort().map((key, i) => ({
    key, self: key === me, name: names[key] ?? 'Former reviewer',
    color: 'hsl(' + (350 + i * 137.5) % 360 + ' 65% 27%)',
  }))
  function cursorsFor(page: number) {
    const cursors: RemoteCursor[] = []
    for (const reviewer of reviewers) {
      if (reviewer.self) continue
      let recent: Pointer | undefined
      for (const [key, pointer] of locations) {
        if (pointer.page === page && members[key] === reviewer.key && (!recent || recent.seen < pointer.seen)) recent = pointer
      }
      if (recent) cursors.push({ ...recent, ...reviewer })
    }
    return cursors
  }

  return { status, historyRevision, revisionFor: (number: number) => revision + (pages[number] ?? 0), reviewers, cursorsFor, move: (point: Point | null, target = page) => send.current(point && { ...point, page: target }) }
}
