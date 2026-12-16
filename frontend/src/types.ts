import type { Rect } from './geometry'

export type Annotation = Rect & { id: number; comment: string }
