import type { Annotation } from '../types'

export default function AnnotationList({ notes, remove, busy }: {
  notes: Annotation[]
  remove: (id: string) => void
  busy: string
}) {
  if (!notes.length) return <p>No saved annotations yet.</p>
  return <ol>
    {notes.map((note, index) => <li key={note.id}>
      <span>{index + 1}</span>
      <div>{note.comment}</div>
      <button className="plain" disabled={!!busy} onClick={() => remove(note.id)}>
        {busy === note.id ? 'Deleting…' : 'Delete'}
      </button>
    </li>)}
  </ol>
}
