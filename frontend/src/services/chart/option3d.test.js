import assert from 'node:assert/strict'
import test from 'node:test'

import { build3dOption } from './option3d.js'

const point = { x: 0, y: 2, z: 5 }
const xyz = [0, 2, 5]
const voxel = [...xyz, 8]
const data = {
  axis_labels: { x: '经度' },
  points: [point], bars: [point], trajectory: [xyz], z: [xyz],
  voxels: [voxel], value_range: { min: -1, max: 10 },
}

for (const [type, seriesType, expected] of [
  ['scatter3d', 'scatter3D', point],
  ['surface3d', 'surface', xyz],
  ['bar3d', 'bar3D', xyz],
  ['line3d', 'line3D', xyz],
  ['volume3d', 'scatter3D', voxel],
]) {
  test(`${type} preserves coordinates and tooltip`, () => {
    const option = build3dOption(type, { data }, '示例')
    assert.equal(option.title.text, '示例')
    assert.equal(option.xAxis3D.name, '经度')
    assert.equal(option.yAxis3D.name, 'Y轴')
    assert.equal(option.series[0].type, seriesType)
    assert.deepEqual(option.series[0].data, [expected])
    const suffix = type === 'volume3d' ? '<br/>值: 8' : ''
    assert.equal(option.tooltip.formatter({ data: expected }), 'X: 0<br/>Y: 2<br/>Z: 5' + suffix)
    if (type === 'volume3d') {
      assert.equal(option.visualMap.min, -1)
      assert.equal(option.visualMap.max, 10)
    }
  })
}
