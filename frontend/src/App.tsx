import { useRef, useState } from 'react'
import ImageViewer from './components/ImageViewer'
import AnnotationList from './components/AnnotationList'
import type { Annotation } from './types'
import type { Rect } from './geometry'

export default function App() {
  const picker = useRef<HTMLInputElement>(null)
  const request = useRef(0)
  const nextId = useRef(1)
  const [file, setFile] = useState<{ image: HTMLImageElement; name: string; key: number }>()
  const [notes, setNotes] = useState<Annotation[]>([])
  const [draft, setDraft] = useState<Rect | null>(null)
  const [message, setMessage] = useState('')

  async function load(input: File) {
    const key = ++request.current
    const image = new Image()
    const url = URL.createObjectURL(input)
    setMessage('Opening image…')
    try {
      image.src = url
      await image.decode()
      if (key !== request.current) return
      setFile({ image, name: input.name, key })
      setNotes([])
      setDraft(null)
      setMessage('')
    } catch {
      if (key === request.current) setMessage('Could not open this file. Choose a valid image.')
    } finally {
      URL.revokeObjectURL(url)
    }
  }

  return <>
    <header>
      <h1>Image review</h1>
      <input hidden ref={picker} type="file" accept="image/*" onChange={event => {
        const input = event.target.files?.[0]
        event.target.value = ''
        if (input) void load(input)
      }} />
      <button onClick={() => picker.current?.click()}>Select image</button>
    </header>
    {message && <p role="status">{message}</p>}
    <main>
      <section>
        <h2>{file?.name ?? 'Document viewer'}</h2>
        <div className="stage">
          {file ? <ImageViewer key={file.key} image={file.image} notes={notes} draft={draft}
            onDraw={rect => {
              setDraft(rect)
              setMessage(rect ? '' : 'Draw a region at least 6 pixels wide and tall.')
            }} /> : <div><strong>Select an image to begin</strong><p>Your image stays in this browser tab.</p></div>}
        </div>
        {file && <p>Drag to mark a region. Opening another image clears all comments.</p>}
      </section>
      <aside>
        <h2>Annotations ({notes.length})</h2>
        {draft && <form onSubmit={event => {
          event.preventDefault()
          const comment = String(new FormData(event.currentTarget).get('comment')).trim()
          if (!comment) return
          setNotes([...notes, { ...draft, comment, id: nextId.current++ }])
          setDraft(null)
        }}>
          <label>New comment<textarea autoFocus required name="comment" rows={4} /></label>
          <button>Save</button>
          <button type="button" className="plain" onClick={() => setDraft(null)}>Cancel</button>
        </form>}
        <AnnotationList notes={notes} remove={id => setNotes(notes.filter(note => note.id !== id))} />
      </aside>
    </main>
  </>
}
