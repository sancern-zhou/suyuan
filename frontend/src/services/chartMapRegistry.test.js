import test from 'node:test'
import assert from 'node:assert/strict'
import {
  applyDefaultRoam,
  applyMapBounds,
  applyMapPointOverlays,
  canonicalizeMapSeriesNames,
  collectMapCityNames,
  collectMapNames,
  computeGeoBounds,
  createChartMapRegistrar,
  districtKey,
  lookupMapAsset,
  normalizeMapSeriesData,
  prepareChartMapOption,
} from './chartMapRegistry.js'

const henan = {
  type: 'FeatureCollection',
  features: [
    {
      type: 'Feature',
      properties: { name: '郑州市' },
      geometry: { type: 'Polygon', coordinates: [[[113, 34], [114, 35], [113.5, 34.5], [113, 34]]] },
    },
    {
      type: 'Feature',
      properties: { name: '洛阳市' },
      geometry: { type: 'MultiPolygon', coordinates: [[[[112, 33], [113, 34], [112.5, 33.5], [112, 33]]]] },
    },
  ],
}

const timelineOption = () => ({
  timeline: { data: ['00:00', '01:00'] },
  series: [{ type: 'map', map: 'henan', data: [['郑州市', 42]] }],
  options: [{ series: [{ data: [['洛阳市', 44]] }] }],
})

const districtGeo = {
  type: 'FeatureCollection',
  features: [
    { type: 'Feature', properties: { name: '魏都区' }, geometry: { type: 'Polygon', coordinates: [[[113.8, 34.0], [113.85, 34.05]]] } },
    { type: 'Feature', properties: { name: '禹州市' }, geometry: { type: 'Polygon', coordinates: [[[113.4, 34.1], [113.5, 34.2]]] } },
    { type: 'Feature', properties: { name: '襄城县' }, geometry: { type: 'Polygon', coordinates: [[[113.4, 33.8], [113.5, 33.9]]] } },
  ],
}

test('districtKey strips administrative suffixes', () => {
  assert.equal(districtKey('禹州市'), '禹州')
  assert.equal(districtKey('襄城县'), '襄城')
  assert.equal(districtKey('魏都区'), '魏都')
  assert.equal(districtKey('禹州'), '禹州')
  assert.equal(districtKey(''), '')
})

test('applyMapPointOverlays adds value-colored center and station markers', () => {
  const geo = {
    ...districtGeo,
    pointRegions: {
      示范区: [[113.85, 34.08], [113.9, 34.05]],
      开发区: [[113.79, 33.99]],
    },
  }
  const option = {
    visualMap: {
      type: 'piecewise',
      pieces: [
        { min: 0, max: 50, color: '#00e400' },
        { min: 50, max: 100, color: '#ff7e00' },
      ],
    },
    series: [{
      type: 'map',
      map: '许昌市',
      data: [{ name: '禹州市', value: 30 }, { name: '示范区', value: 80 }],
    }],
    options: [{
      series: [{ data: [{ name: '禹州市', value: 40 }, { name: '开发区', value: 20 }] }],
    }],
  }
  applyMapPointOverlays(option, geo, '许昌市')
  const base = option.series[0].markPoint.data
  // 示范区：中心标签点 + 2 个站点 = 3 个标记，按 80 取第二档颜色。
  assert.equal(base.length, 3)
  assert.deepEqual(base[0].coord, [113.875, 34.065])
  assert.equal(base[0].itemStyle.color, '#ff7e00')
  assert.equal(base[0].label.show, true)
  assert.equal(base[1].label.show, false)
  const frame = option.options[0].series[0].markPoint.data
  // 开发区：中心 + 1 站点 = 2 个标记，按 20 取第一档颜色。
  assert.equal(frame.length, 2)
  assert.equal(frame[0].itemStyle.color, '#00e400')
})

test('applyMapPointOverlays ignores geojson without pointRegions or other maps', () => {
  const option = { series: [{ type: 'map', map: '许昌市', data: [{ name: '示范区', value: 1 }] }] }
  applyMapPointOverlays(option, districtGeo, '许昌市')
  assert.equal(option.series[0].markPoint, undefined)

  const other = { series: [{ type: 'map', map: '河南省', data: [{ name: '示范区', value: 1 }] }] }
  applyMapPointOverlays(other, { ...districtGeo, pointRegions: { 示范区: [[113.8, 34.0]] } }, '许昌市')
  assert.equal(other.series[0].markPoint, undefined)
})

test('canonicalizeMapSeriesNames aligns short district names but leaves unknown zones', () => {
  const option = {
    series: [{
      type: 'map',
      map: '许昌市',
      data: [
        { name: '禹州', value: 1 },
        { name: '许昌市魏都区', value: 2 },
        { name: '示范区', value: 3 },
      ],
    }],
  }
  canonicalizeMapSeriesNames(option, districtGeo, '许昌市')
  assert.deepEqual(
    option.series[0].data.map(item => item.name),
    ['禹州市', '魏都区', '示范区'],
  )
})

test('collectMapNames walks timeline layers and geo components', () => {
  const option = timelineOption()
  option.geo = { map: 'china' }
  assert.deepEqual(collectMapNames(option), ['henan', 'china'])
  assert.deepEqual(collectMapNames({ series: [{ type: 'bar', data: [1] }] }), [])
})

test('normalizeMapSeriesData converts pairs in base and timeline-aligned layers', () => {
  const option = timelineOption()
  normalizeMapSeriesData(option)
  assert.deepEqual(option.series[0].data, [{ name: '郑州市', value: 42 }])
  assert.deepEqual(option.options[0].series[0].data, [{ name: '洛阳市', value: 44 }])
})

test('normalizeMapSeriesData converts name-value dicts and keeps non-map series', () => {
  const option = {
    series: [
      { type: 'map', map: 'henan', data: { 郑州市: 42 } },
      { type: 'line', data: [['2026-12-02', 1]] },
    ],
  }
  normalizeMapSeriesData(option)
  assert.deepEqual(option.series[0].data, [{ name: '郑州市', value: 42 }])
  assert.deepEqual(option.series[1].data, [['2026-12-02', 1]])
})

test('collectMapCityNames gathers base and timeline city names for the target map', () => {
  const option = timelineOption()
  option.series.push({ type: 'map', map: 'china', data: [{ name: '北京市', value: 1 }] })
  assert.deepEqual(collectMapCityNames(option, 'henan'), ['郑州市', '洛阳市'])
  assert.deepEqual(collectMapCityNames(option, 'china'), ['北京市'])
})

test('computeGeoBounds matches normalized city names across geometry types', () => {
  assert.deepEqual(
    computeGeoBounds(henan, ['郑州市', '洛阳']),
    [[112, 35], [114, 33]],
  )
  assert.equal(computeGeoBounds(henan, ['不存在市']), null)
  assert.equal(computeGeoBounds(null, ['郑州市']), null)
})

test('applyMapBounds fills map series, timeline layers and geo, without overriding view config', () => {
  const bounds = [[112, 35], [114, 33]]
  const option = timelineOption()
  option.geo = { map: 'henan' }
  applyMapBounds(option, 'henan', bounds)
  assert.deepEqual(option.series[0].boundingCoords, bounds)
  assert.deepEqual(option.options[0].series[0].boundingCoords, bounds)
  assert.deepEqual(option.geo.boundingCoords, bounds)

  const untouched = { series: [{ type: 'map', map: 'henan', zoom: 1.2 }] }
  applyMapBounds(untouched, 'henan', bounds)
  assert.equal(untouched.series[0].boundingCoords, undefined)
})

test('lookupMapAsset resolves by exact and normalized key', () => {
  assert.equal(lookupMapAsset({ henan }, 'henan'), henan)
  assert.equal(lookupMapAsset({ Henan: henan }, 'HENAN'), henan)
  assert.equal(lookupMapAsset({ henan }, 'china'), null)
  assert.equal(lookupMapAsset(null, 'henan'), null)
})

test('registrar dedupes concurrent fetches and registers once', async () => {
  const registered = []
  let fetchCalls = 0
  const registrar = createChartMapRegistrar({
    fetchImpl: async () => {
      fetchCalls += 1
      return new Response(JSON.stringify(henan), { status: 200 })
    },
    hasMap: () => false,
    registerMap: (name, geojson) => registered.push([name, geojson]),
  })
  const [first, second] = await Promise.all([registrar.ensure('henan'), registrar.ensure('henan')])
  assert.equal(fetchCalls, 1)
  assert.deepEqual(registered, [['henan', henan]])
  assert.deepEqual(first, henan)
  assert.deepEqual(second, henan)
  // 命中缓存后不再请求。
  await registrar.ensure('henan')
  assert.equal(fetchCalls, 1)
})

test('registrar falls back to the national endpoint on unknown region', async () => {
  const urls = []
  const registered = []
  const registrar = createChartMapRegistrar({
    fetchImpl: async url => {
      urls.push(url)
      if (urls.length === 1) return new Response('{"detail":"unknown"}', { status: 404 })
      return new Response(JSON.stringify(henan), { status: 200 })
    },
    hasMap: () => false,
    registerMap: (name, geojson) => registered.push([name, geojson]),
  })
  await registrar.ensure('atlantis')
  assert.match(urls[0], /region=atlantis$/)
  assert.ok(urls[1].endsWith('/api/map-assets'))
  assert.deepEqual(registered, [['atlantis', henan]])
})

test('registrar rejects non-FeatureCollection payloads and allows retry after failure', async () => {
  let attempts = 0
  let failing = true
  const registrar = createChartMapRegistrar({
    fetchImpl: async () => {
      attempts += 1
      if (failing) return new Response('{"broken":true}', { status: 200 })
      return new Response(JSON.stringify(henan), { status: 200 })
    },
    hasMap: () => false,
    registerMap: () => {},
  })
  await assert.rejects(registrar.ensure('henan'), /invalid map geojson/)
  failing = false
  const geojson = await registrar.ensure('henan')
  assert.equal(attempts, 2)
  assert.deepEqual(geojson, henan)
})

test('prepareChartMapOption registers inline mapAssets without fetching and fits bounds', async () => {
  const option = timelineOption()
  const fetched = []
  const registered = []
  const registrar = createChartMapRegistrar({
    fetchImpl: async url => {
      fetched.push(url)
      return new Response('{}', { status: 200 })
    },
    hasMap: () => false,
    registerMap: (name, geojson) => registered.push([name, geojson]),
  })
  await prepareChartMapOption(option, { mapAssets: { henan }, registrar })
  assert.deepEqual(fetched, [])
  assert.deepEqual(registered, [['henan', henan]])
  assert.deepEqual(option.series[0].data, [{ name: '郑州市', value: 42 }])
  assert.deepEqual(option.series[0].boundingCoords, [[112, 35], [114, 33]])
})

test('prepareChartMapOption falls back to the registrar for legacy snapshots', async () => {
  const option = { series: [{ type: 'map', map: 'henan', data: [['郑州市', 42]] }] }
  let fetchCalls = 0
  const registrar = createChartMapRegistrar({
    fetchImpl: async () => {
      fetchCalls += 1
      return new Response(JSON.stringify(henan), { status: 200 })
    },
    hasMap: () => false,
    registerMap: () => {},
  })
  await prepareChartMapOption(option, { registrar })
  assert.equal(fetchCalls, 1)
  assert.deepEqual(option.series[0].data, [{ name: '郑州市', value: 42 }])
  // 该快照只含郑州市，包围盒收敛到郑州要素。
  assert.deepEqual(option.series[0].boundingCoords, [[113, 35], [114, 34]])
})

test('applyDefaultRoam injects roam on map series, geo and timeline layers, keeping explicit values', () => {
  const option = {
    geo: { map: 'henan' },
    series: [
      { type: 'map', map: 'henan', roam: false, data: [] },
      { type: 'scatter', data: [] },
    ],
    options: [{ series: [{ type: 'map', map: 'henan', data: [] }], geo: { map: 'henan' } }],
  }
  applyDefaultRoam(option)
  assert.equal(option.series[0].roam, false)
  assert.equal(option.series[1].roam, undefined)
  assert.equal(option.geo.roam, true)
  assert.equal(option.options[0].series[0].roam, true)
  assert.equal(option.options[0].geo.roam, true)
  // baseOption 里的 geo 同样补默认。
  const timeline = { baseOption: { geo: { map: 'henan' } }, options: [] }
  applyDefaultRoam(timeline)
  assert.equal(timeline.baseOption.geo.roam, true)
})

test('prepareChartMapOption enables roam by default and honors explicit false', async () => {
  const withRoam = { series: [{ type: 'map', map: 'henan', data: [['郑州市', 42]] }] }
  await prepareChartMapOption(withRoam, { mapAssets: { henan } })
  assert.equal(withRoam.series[0].roam, true)

  const noRoam = { series: [{ type: 'map', map: 'henan', roam: false, data: [['郑州市', 42]] }] }
  await prepareChartMapOption(noRoam, { mapAssets: { henan } })
  assert.equal(noRoam.series[0].roam, false)
})

test('prepareChartMapOption leaves non-map options untouched', async () => {
  const option = { series: [{ type: 'bar', data: [1, 2] }] }
  await prepareChartMapOption(option, {})
  assert.deepEqual(option, { series: [{ type: 'bar', data: [1, 2] }] })
})
