/** Check coordinate invariants independently of canvas rasterization and browser timing. */

import test from 'node:test'
import assert from 'node:assert/strict'
import { keyboardRect, point, rectangle, pixels, fit, viewport, zoomAtCenter, imagePoint, viewPoint } from '../src/geometry.ts'

const box = { left: 10, top: 20, width: 400, height: 200 }
const region = { x: .25, y: .25, width: .5, height: .5 }

test('offset CSS coordinates map to normalized image coordinates', () => {
  assert.deepEqual(point(110, 70, box), { x: .25, y: .25 })
})
test('resizing and doubled backing resolution preserve proportions', () => {
  assert.deepEqual(pixels(region, box), { x: 100, y: 50, width: 200, height: 100 })
  assert.deepEqual(pixels(region, { width: 800, height: 400 }), { x: 200, y: 100, width: 400, height: 200 })
})
test('all four drag directions produce the same region', () => {
  for (const x of [.25,.75]) for (const y of [.25,.75])
    assert.deepEqual(rectangle({x,y}, {x:1-x,y:1-y}, box), region)
})
test('captured pointers outside all edges clamp to the image', () => {
  assert.deepEqual(rectangle(point(-50, 500, box), point(900, -1, box), box),
    { x: 0, y: 0, width: 1, height: 1 })
})
test('reject clicks, thin strips and tiny clipped regions, accept six pixels', () => {
  for (const [x,y] of [[10,20],[15,100],[100,25],[10,120]])
    assert.equal(rectangle(point(10,20,box),point(x,y,box),box),null)
  assert.equal(rectangle(point(406,30,box),point(600,300,box),box),null)
  assert.ok(rectangle(point(10,20,box),point(16,26,box),box))
})

test('every zoom maps the cropped view to the same original image', () => {
  for (const zoom of [1, 2, 4, 8]) {
    const view = zoomAtCenter(fit, zoom)
    assert.deepEqual(imagePoint({ x: .5, y: .5 }, view), { x: .5, y: .5 })
    assert.deepEqual(imagePoint({ x: 0, y: 1 }, view), { x: .5 - .5 / zoom, y: .5 + .5 / zoom })
    assert.deepEqual(zoomAtCenter(view, 1), fit)
  }
})
test('panning cannot reveal space outside the image', () => {
  const view = viewport(4, 2, -3)
  assert.deepEqual(view, { zoom: 4, x: .75, y: 0 })
  assert.deepEqual(imagePoint({ x: 1, y: 1 }, view), { x: 1, y: .25 })
})

test('remote cursor projection inverts pointer mapping and clips offscreen points', () => {
  for (const zoom of [1, 2, 4, 8]) {
    const crop = viewport(zoom, .25, .125)
    for (const p of [{ x: 0, y: 0 }, { x: .25, y: .75 }, { x: 1, y: 1 }]) {
      assert.deepEqual(viewPoint(imagePoint(p, crop), crop), p)
    }
    if (zoom > 1) {
      assert.equal(viewPoint({ x: 0, y: .25 }, crop), null)
      assert.equal(viewPoint({ x: .25, y: 1 }, crop), null)
    }
  }
})

test('keyboard edits use CSS steps and remain inside the visible PDF crop', () => {
  const view = viewport(2, .25, .5, 2)
  const initial = keyboardRect(null, view, box)
  const moved = keyboardRect(initial, view, box, 8, -8)
  assert.ok(Math.abs(moved.x - initial.x - .01) < 1e-9)
  assert.ok(Math.abs(moved.y - initial.y + .01) < 1e-9)
  const small = keyboardRect(moved, view, box, -999, -999, true)
  assert.equal(small.width * 800, 6)
  const edge = keyboardRect(small, view, box, 999, 999)
  assert.equal(edge.x + edge.width, .75)
  assert.equal(edge.y + edge.height, .75)
  assert.equal(keyboardRect(null, fit, { width: 5, height: 50 }), null)
})
