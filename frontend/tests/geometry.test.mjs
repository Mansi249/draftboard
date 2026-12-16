import test from 'node:test'
import assert from 'node:assert/strict'
import { point, rectangle, pixels } from '../src/geometry.ts'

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
