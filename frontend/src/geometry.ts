type Point = { x: number; y: number }
type Size = { width: number; height: number }
export type Rect = Point & Size

const clamp = (n: number) => Math.max(0, Math.min(1, n))

// The image fills the canvas. CSS ratios equal original image ratios at any DPR.
export function point(clientX: number, clientY: number, box: Size & { left: number; top: number }): Point {
  return {
    x: clamp((clientX - box.left) / box.width),
    y: clamp((clientY - box.top) / box.height),
  }
}

export function rectangle(a: Point, b: Point, display: Size): Rect | null {
  const width = Math.abs(a.x - b.x)
  const height = Math.abs(a.y - b.y)
  if (width * display.width < 6 - 1e-9 || height * display.height < 6 - 1e-9) return null
  return { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), width, height }
}

export function pixels(rect: Rect, size: Size): Rect {
  return {
    x: rect.x * size.width, y: rect.y * size.height,
    width: rect.width * size.width, height: rect.height * size.height,
  }
}
