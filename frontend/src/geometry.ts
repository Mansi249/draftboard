/** Convert between browser coordinates, visible crop fractions and normalized full-page coordinates. */

export type Point = { x: number; y: number }
type Size = { width: number; height: number }
export type Rect = Point & Size

const clamp = (n: number) => Math.max(0, Math.min(1, n))

// CSS ratios locate a point in the visible crop at any device pixel ratio.
export function point(clientX: number, clientY: number, box: Size & { left: number; top: number }): Point {
  return {
    x: clamp((clientX - box.left) / box.width),
    y: clamp((clientY - box.top) / box.height),
  }
}

/** Normalize either drag direction and apply the minimum size in displayed pixels. */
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

export type View = Point & { zoom: number; vertical?: number }
export const fit: View = { zoom: 1, x: 0, y: 0 }

// Position the top-left of the visible crop in original-image fractions.
export function viewport(zoom: number, x: number, y: number, vertical = 1): View {
  // The crop spans 1 / scale of the original, so its far edge reaches 1 at this maximum offset.
  const limit = (v: number, scale: number) => Math.max(0, Math.min(1 - 1 / scale, v))
  const crop = { zoom, x: limit(x, zoom), y: limit(y, zoom * vertical) }
  return vertical === 1 ? crop : { ...crop, vertical }
}

export function zoomAround(view: View, zoom: number, anchor: Point) {
  // Keep origin + anchor / zoom constant at the pointer until a page boundary limits travel.
  const delta = 1 / view.zoom - 1 / zoom
  const vertical = view.vertical ?? 1
  return viewport(zoom, view.x + anchor.x * delta, view.y + anchor.y * delta / vertical, vertical)
}

export function zoomAtCenter(view: View, zoom: number) {
  return zoomAround(view, zoom, { x: .5, y: .5 })
}

/** Undo the crop and zoom before saving rectangles or sending cursors. */
export function imagePoint(p: Point, view: View): Point {
  return { x: clamp(view.x + p.x / view.zoom), y: clamp(view.y + p.y / view.zoom / (view.vertical ?? 1)) }
}

/** Invert imagePoint for remote pointers and hide those outside the visible crop. */
export function viewPoint(p: Point, view: View): Point | null {
  const x = (p.x - view.x) * view.zoom
  const y = (p.y - view.y) * view.zoom * (view.vertical ?? 1)
  return x < 0 || x > 1 || y < 0 || y > 1 ? null : { x, y }
}

/** Move in visible CSS pixels, then store the result in full-page fractions.
 * The visible PDF slice can have different horizontal and vertical scales.
 */
export function keyboardRect(rect: Rect | null, view: View, size: Size,
                             dx = 0, dy = 0, resize = false): Rect | null {
  if (size.width < 6 || size.height < 6) return null
  const full = { width: size.width * view.zoom, height: size.height * view.zoom * (view.vertical ?? 1) }
  const start = imagePoint({ x: .35, y: .35 }, view)
  const bounds = imagePoint({ x: 1, y: 1 }, view)
  const axis = (origin: number, end: number, position: number, length: number, delta: number, pixels: number) => {
    const minimum = 6 / pixels
    const span = Math.min(end - origin, Math.max(minimum, length))
    const at = Math.max(origin, Math.min(end - span, position + (resize ? 0 : delta / pixels)))
    return [at, Math.max(minimum, Math.min(end - at, span + (resize ? delta / pixels : 0)))]
  }
  const [x, width] = axis(view.x, bounds.x, rect?.x ?? start.x, rect?.width ?? .3 / view.zoom, dx, full.width)
  const [y, height] = axis(view.y, bounds.y, rect?.y ?? start.y, rect?.height ?? .3 * size.height / full.height, dy, full.height)
  return { x, y, width, height }
}
