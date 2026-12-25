/** Shared browser contracts. A document ID identifies one file while series_id spans its revision history. */

import type { Rect } from './geometry'

export type Identity = { id: string; name: string }
export type Account = Identity & { email: string; email_verified: boolean; csrf: string }
export type Role = 'owner' | 'editor' | 'reviewer' | 'viewer'
export type Member = Identity & { email: string | null; role: Role }
export type DiscussionChange = { resolved: boolean; expected: 'open' | 'awaiting' | 'resolved' } | {
  comment: string
  reference_id?: string
  reference_page?: number
  submit?: boolean
}
export type ReviewDocument = {
  role: Role
  revision_notes: string | null
  id: string
  series_id: string
  version_number: number
  original_filename: string
  content_type: string
  width: number
  height: number
  page_count: number
  thumbnail_status: 'none' | 'pending' | 'processing' | 'ready' | 'failed'
  size_bytes: number
  created_at: string
}

export type Draft = Rect & { comment: string }
export type Reply = { id: string; author: Identity | null; reviewer_id: string | null; reference_id: string | null; reference_page: number | null; comment: string; created_at: string }
export type Annotation = Draft & {
  id: string
  document_id: string
  page: number
  created_at: string
  author: Identity | null
  awaiting_review: boolean
  resolved: boolean
  replies: Reply[]
}
