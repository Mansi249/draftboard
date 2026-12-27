/** Own the library cursor, URL selection and writes that can change both. */
import { useCallback, useEffect, useRef, useState } from 'react'
import * as api from './api'
import type { ReviewDocument } from './types'

/** Read the logical series and optional pinned version from a shareable URL. */
function selectedId() {
  const params = new URL(location.href).searchParams
  return { series: params.get('document'), version: params.get('version'), page: Number(params.get('page')) || 1 }
}

export function useDocuments(verified: boolean) {
  const confirmation = useRef<HTMLDialogElement>(null)
  const [revisionFile, setRevisionFile] = useState<File>()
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
  const [more, setMore] = useState<string>()
  const [cursor, setCursor] = useState<{ after: string; verified: boolean }>()
  const [loading, setLoading] = useState(true)
  const [refresh, setRefresh] = useState(0)
  const [uploading, setUploading] = useState(false)
  const [uploaded, setUploaded] = useState('')
  const [error, setError] = useState('')
  const pendingUpload = useRef<AbortController | null>(null)
  useEffect(() => () => pendingUpload.current?.abort(), [])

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
    const after = cursor?.verified === verified ? cursor.after : undefined
    api.documents(controller.signal, after)
      .then(({ rows, next }) => {
        if (controller.signal.aborted) return
        setMore(next)
        setDocs(previous => {
          if (!after) return rows
          // A revision can move a series while the library is being paged.
          const seen = new Set(previous.map(row => row.series_id))
          return [...previous, ...rows.filter(row => !seen.has(row.series_id))]
        })
      })
      .catch(err => { if (!controller.signal.aborted) setError(api.message(err)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [refresh, verified, cursor])

  // An unpinned URL opens the latest once. Later snapshots only update the library.
  useEffect(() => {
    const { series, version } = selection
    setHistoryError('')
    if (!series) { setChecking(false); return }
    const controller = new AbortController()
    setChecking(true)
    api.versions(series, controller.signal).then(rows => {
      if (controller.signal.aborted) return
      // The periodic repair read usually returns identical history. Keep the
      // array stable for version selectors when immutable metadata is unchanged.
      setVersions(previous => previous.length === rows.length && previous.every((item, i) =>
        item.id === rows[i].id && item.role === rows[i].role &&
        item.thumbnail_status === rows[i].thumbnail_status) ? previous : rows)
      const latest = rows[0]
      setDoc(current => {
        if (!current) return version ? rows.find(row => row.id === version) : latest
        return current.role === latest.role ? current : rows.find(row => row.id === current.id)
      })
      setDocs(list => {
        const index = list.findIndex(item => item.series_id === series)
        const prior = list[index]
        if (!prior || prior.version_number > latest.version_number ||
            (prior.id === latest.id && prior.role === latest.role && prior.thumbnail_status === latest.thumbnail_status))
          return list
        return list.map((item, i) => i === index ? latest : item)
      })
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
  }, [selection, revision, refresh, verified])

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
    if (pendingUpload.current) return
    const controller = new AbortController()
    pendingUpload.current = controller
    const start = navigation.current
    setUploaded('')
    setUploading(true)
    setError('')
    try {
      const saved = await api.upload(file, target, notes, controller.signal)
      if (controller.signal.aborted) return
      setDocs(list => list.some(row => row.series_id === saved.series_id && row.version_number > saved.version_number)
        ? list : [saved, ...list.filter(row => row.series_id !== saved.series_id)])
      if (start === navigation.current) select(saved, 'uploaded')
      setUploaded(target ? 'Version ' + saved.version_number + ' uploaded.' : 'Document uploaded.')
    } catch (err) {
      if (!controller.signal.aborted) setError(api.message(err))
    } finally {
      pendingUpload.current = null
      if (!controller.signal.aborted) setUploading(false)
    }
  }

  const latest = versions[0]
  function chooseFile(series?: string) {
    uploadTarget.current = series
    picker.current?.click()
  }

  function reload() {
    setCursor(undefined)
    setRefresh(n => n + 1)
  }

  return { confirmation, revisionFile, setRevisionFile, picker, uploadTarget, chooseFile, upload,
    uploading, uploaded, error, setError, selection, active, doc, versions, latest, checking,
    refreshHistory, historyError, docs, loading, more, loadMore: () => {
      if (more) setCursor({ after: more, verified })
    }, reload, select }
}
