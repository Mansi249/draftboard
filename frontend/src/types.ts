import type { Rect } from './geometry'

export type ReviewDocument = {
  id: string
  original_filename: string
  content_type: string
  width: number
  height: number
  size_bytes: number
  created_at: string
}

export type Draft = Rect & { comment: string }
export type Annotation = Draft & { id: string; document_id: string; created_at: string }
