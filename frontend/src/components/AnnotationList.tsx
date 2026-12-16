import type { Annotation } from '../types'

export default function AnnotationList({ notes, remove }: {
  notes: Annotation[]
  remove: (id: number) => void
}) {
  if (!notes.length) return <p>No saved annotations yet.</p>
  return <ol>
    {notes.map((note, index) => <li key={note.id}>
      <span>{index + 1}</span>
      <div>{note.comment}</div>
      <button className="plain" onClick={() => remove(note.id)}>Delete</button>
    </li>)}
  </ol>
}
