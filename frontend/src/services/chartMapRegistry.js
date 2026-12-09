// 共享 ECharts 地图渲染支持：为 chart-spec 解析地图 GeoJSON 并把系列数据
// 规范为 ECharts map 系列要求的 {name, value} 结构。
//
// 数据来源优先级：
// 1. chart-spec 快照内嵌的 `mapAssets`（发布时由后端注入省级边界，App 离线可用）；
// 2. 共享资产接口 `/api/map-assets?region=<名称>`（全国/单省，历史快照兜底，仅 Web）。
//
// 本模块不导入 echarts，依赖经 createChartMapRegistrar 注入，便于单测。

export const MAP_ASSET_ENDPOINT = '/api/map-assets'

const NATIONAL_KEYS = new Set([
  '', 'china', 'zhongguo', '中国', '全国', 'all', 'national', 'country',
])

export function normalizeMapKey(value) {
  return String(value ?? '').trim().toLowerCase().replace(/\s+/g, '')
}

function normalizeCityKey(value) {
  return String(value ?? '').trim().replace(/(自治州|地区|盟|市)$/u, '')
}

const ADMIN_SUFFIXES = [
  '特别行政区', '维吾尔自治区', '壮族自治区', '回族自治区', '自治区',
  '自治县', '自治旗', '市辖区', '地区', '盟', '省', '市', '县', '区', '旗',
]

// 行政区名归一化：去空白与尾部行政级别后缀（甲市/甲 -> 甲）。
export function districtKey(value) {
  const text = String(value ?? '').trim().replace(/[ 　]/g, '')
  if (!text) return ''
  for (const suffix of ADMIN_SUFFIXES) {
    if (text.endsWith(suffix) && text.length > suffix.length) {
      return text.slice(0, -suffix.length)
    }
  }
  return text
}

function isMapSeries(series) {
  return Boolean(series && typeof series === 'object'
    && (series.type === 'map' || (!series.type && series.map)))
}

function seriesList(layer) {
  if (!layer || typeof layer !== 'object') return []
  const series = layer.series
  if (Array.isArray(series)) return series
  if (series && typeof series === 'object') return [series]
  return []
}

function geoList(layer) {
  if (!layer || typeof layer !== 'object') return []
  const geo = layer.geo
  if (Array.isArray(geo)) return geo
  if (geo && typeof geo === 'object') return [geo]
  return []
}

// 收集 option（含 timeline options/baseOption 与 geo 组件）引用的全部地图名。
export function collectMapNames(option) {
  const names = []
  const seen = new Set()
  const walk = layer => {
    if (!layer || typeof layer !== 'object') return
    for (const series of seriesList(layer)) {
      if (isMapSeries(series) && series.map) {
        const name = String(series.map)
        if (!seen.has(name)) {
          seen.add(name)
          names.push(name)
        }
      }
    }
    for (const geo of geoList(layer)) {
      if (geo && geo.map) {
        const name = String(geo.map)
        if (!seen.has(name)) {
          seen.add(name)
          names.push(name)
        }
      }
    }
    if (layer.baseOption) walk(layer.baseOption)
    if (Array.isArray(layer.options)) layer.options.forEach(walk)
  }
  walk(option)
  return names
}

// ECharts map 系列只认数据项的 name 字段；[name, value] 数组与
// {城市: 值} 字典都不会命中区域。timeline 层 series 按 base 序号对齐。
function normalizeSeriesData(series) {
  const data = series.data
  if (Array.isArray(data)) {
    let changed = false
    const converted = data.map(item => {
      if (Array.isArray(item) && item.length && typeof item[0] === 'string') {
        changed = true
        return { name: item[0], value: item.length > 1 ? item[1] : null }
      }
      return item
    })
    if (changed) series.data = converted
  } else if (data && typeof data === 'object') {
    series.data = Object.entries(data).map(([name, value]) => ({ name, value }))
  }
}

export function normalizeMapSeriesData(option) {
  if (!option || typeof option !== 'object') return option
  const baseSeries = seriesList(option)
  const mapFlags = baseSeries.map(isMapSeries)
  baseSeries.forEach(series => {
    if (isMapSeries(series)) normalizeSeriesData(series)
  })
  if (Array.isArray(option.options)) {
    option.options.forEach(layer => {
      seriesList(layer).forEach((series, index) => {
        if (isMapSeries(series) || mapFlags[index]) normalizeSeriesData(series)
      })
    })
  }
  return option
}

// 把 map 数据项名称对齐到 GeoJSON 要素名（支持区县短名/带父级前缀）。
export function canonicalizeMapSeriesNames(option, geojson, mapName) {
  if (!option || typeof option !== 'object'
    || !geojson || geojson.type !== 'FeatureCollection') return option
  const names = (geojson.features || [])
    .map(feature => feature?.properties?.name)
    .filter(name => typeof name === 'string' && name.trim())
  if (!names.length) return option
  const exact = new Set(names)
  const byKey = new Map()
  names.forEach(name => {
    const key = districtKey(name)
    if (!byKey.has(key)) byKey.set(key, name)
  })
  const canonical = value => {
    const text = String(value ?? '').trim()
    if (!text) return text
    if (exact.has(text)) return text
    const key = districtKey(text)
    if (byKey.has(key)) return byKey.get(key)
    const contained = names.filter(name => text.includes(name))
    return contained.length
      ? contained.sort((a, b) => b.length - a.length)[0]
      : text
  }
  const target = mapName == null ? null : String(mapName)
  const matches = series => isMapSeries(series)
    && (target == null || String(series.map || '') === target)
  const canonicalizeSeries = series => {
    const data = Array.isArray(series?.data) ? series.data : []
    data.forEach(item => {
      if (item && typeof item === 'object' && !Array.isArray(item)
        && typeof item.name === 'string') {
        item.name = canonical(item.name)
      }
    })
  }
  const baseSeries = seriesList(option)
  const flags = baseSeries.map(matches)
  baseSeries.forEach((series, index) => {
    if (flags[index]) canonicalizeSeries(series)
  })
  if (Array.isArray(option.options)) {
    option.options.forEach(layer => {
      seriesList(layer).forEach((series, index) => {
        if (flags[index] || matches(series)) canonicalizeSeries(series)
      })
    })
  }
  return option
}

function visualMapPieces(option) {
  const visualMap = Array.isArray(option?.visualMap) ? option.visualMap[0] : option?.visualMap
  return Array.isArray(visualMap?.pieces) ? visualMap.pieces : []
}

function pieceColorForValue(pieces, value) {
  const number = Number(value)
  if (!Number.isFinite(number)) return null
  for (const piece of pieces) {
    if (!piece) continue
    const lower = piece.gte != null ? number >= piece.gte
      : piece.gt != null ? number > piece.gt
        : piece.min != null ? number >= piece.min : true
    const upper = piece.lte != null ? number <= piece.lte
      : piece.lt != null ? number < piece.lt
        : piece.max != null ? number <= piece.max : true
    if (lower && upper) return piece.color || null
  }
  return null
}

// 无行政边界的功能区（geojson.pointRegions）叠加为 markPoint 散点：
// 每个功能区一个中心标签点 + 若干站点小圆点，按 visualMap 分级着色。
// 仅用于无边界区域，不伪造多边形。
export function applyMapPointOverlays(option, geojson, mapName) {
  const regions = geojson?.pointRegions
  if (!option || typeof option !== 'object'
    || !regions || typeof regions !== 'object') return option
  const pointsByRegion = new Map()
  Object.entries(regions).forEach(([name, coords]) => {
    const points = (Array.isArray(coords) ? coords : [])
      .filter(coord => Array.isArray(coord)
        && Number.isFinite(Number(coord[0])) && Number.isFinite(Number(coord[1])))
      .map(coord => [Number(coord[0]), Number(coord[1])])
    if (points.length) pointsByRegion.set(name, points)
  })
  if (!pointsByRegion.size) return option
  const pieces = visualMapPieces(option)
  const target = String(mapName)
  const matches = series => isMapSeries(series) && String(series.map || '') === target
  const build = data => {
    const entries = []
    ;(Array.isArray(data) ? data : []).forEach(item => {
      if (!item || typeof item !== 'object' || Array.isArray(item)) return
      const points = pointsByRegion.get(item.name)
      if (!points) return
      const value = item.value
      const color = pieceColorForValue(pieces, value) || '#5470c6'
      const center = [
        points.reduce((sum, point) => sum + point[0], 0) / points.length,
        points.reduce((sum, point) => sum + point[1], 0) / points.length,
      ]
      entries.push({
        name: item.name,
        value,
        coord: center,
        symbol: 'circle',
        symbolSize: 11,
        itemStyle: { color, borderColor: '#ffffff', borderWidth: 1 },
        label: {
          show: true,
          position: 'top',
          formatter: `${item.name} ${value}`,
          color: '#111827',
          fontSize: 10,
          backgroundColor: 'rgba(255,255,255,0.75)',
          padding: [1, 2],
          borderRadius: 2,
        },
      })
      points.forEach(coord => {
        entries.push({
          name: item.name,
          value,
          coord,
          symbol: 'circle',
          symbolSize: 6,
          itemStyle: { color, borderColor: '#ffffff', borderWidth: 1 },
          label: { show: false },
        })
      })
    })
    return entries
  }
  const baseSeries = seriesList(option)
  const flags = baseSeries.map(matches)
  if (!flags.some(Boolean)) return option
  const baseEntries = build(baseSeries.find((series, index) => flags[index])?.data)
  baseSeries.forEach((series, index) => {
    if (flags[index]) series.markPoint = { data: baseEntries }
  })
  if (Array.isArray(option.options)) {
    option.options.forEach(layer => {
      seriesList(layer).forEach((series, index) => {
        if (flags[index] || matches(series)) {
          series.markPoint = { data: build(series.data) }
        }
      })
    })
  }
  return option
}

// 收集指定地图系列的全部城市名（含 timeline 各帧），用于视野自适应。
export function collectMapCityNames(option, mapName) {
  const target = String(mapName)
  const names = new Set()
  const matches = series => isMapSeries(series)
    && (!series.map || String(series.map) === target)
  const addFrom = series => {
    const data = Array.isArray(series?.data) ? series.data : []
    data.forEach(item => {
      const name = item && typeof item === 'object' && !Array.isArray(item)
        ? item.name
        : Array.isArray(item) ? item[0] : null
      if (typeof name === 'string' && name) names.add(name)
    })
  }
  const baseSeries = seriesList(option)
  baseSeries.forEach(series => {
    if (matches(series)) addFrom(series)
  })
  if (Array.isArray(option.options)) {
    option.options.forEach(layer => {
      seriesList(layer).forEach((series, index) => {
        if (matches(series) || (baseSeries[index] && matches(baseSeries[index]))) addFrom(series)
      })
    })
  }
  return [...names]
}

function eachCoordinate(geometry, visit) {
  const walk = value => {
    if (!Array.isArray(value)) return
    if (typeof value[0] === 'number' && typeof value[1] === 'number') {
      visit(value)
      return
    }
    value.forEach(walk)
  }
  walk(geometry?.coordinates)
}

// 由城市名匹配要素计算 [左上, 右下] 地理包围盒（ECharts boundingCoords 口径）。
export function computeGeoBounds(geojson, cityNames) {
  if (!geojson || geojson.type !== 'FeatureCollection'
    || !Array.isArray(cityNames) || !cityNames.length) return null
  const wanted = new Set(cityNames.map(normalizeCityKey))
  let minLng = Infinity
  let maxLng = -Infinity
  let minLat = Infinity
  let maxLat = -Infinity
  let matched = 0
  for (const feature of geojson.features || []) {
    const name = feature?.properties?.name
    if (typeof name !== 'string' || !wanted.has(normalizeCityKey(name))) continue
    matched += 1
    eachCoordinate(feature.geometry, ([lng, lat]) => {
      if (!Number.isFinite(lng) || !Number.isFinite(lat)) return
      minLng = Math.min(minLng, lng)
      maxLng = Math.max(maxLng, lng)
      minLat = Math.min(minLat, lat)
      maxLat = Math.max(maxLat, lat)
    })
  }
  if (!matched || !Number.isFinite(minLng)) return null
  return [[minLng, maxLat], [maxLng, minLat]]
}

// 把包围盒写到该地图的 map 系列与 geo 组件上；已设置 center/zoom/boundingCoords 的不覆盖。
export function applyMapBounds(option, mapName, bounds) {
  if (!option || !bounds) return option
  const target = String(mapName)
  const apply = entry => {
    if (!entry || typeof entry !== 'object') return
    if (entry.boundingCoords || entry.center != null || entry.zoom != null) return
    entry.boundingCoords = bounds
  }
  const baseSeries = seriesList(option)
  baseSeries.forEach(series => {
    if (isMapSeries(series) && String(series.map) === target) apply(series)
  })
  geoList(option).forEach(geo => {
    if (geo && String(geo.map) === target) apply(geo)
  })
  if (Array.isArray(option.options)) {
    option.options.forEach(layer => {
      seriesList(layer).forEach((series, index) => {
        const base = baseSeries[index]
        const hit = (isMapSeries(series) && (!series.map || String(series.map) === target))
          || (base && isMapSeries(base) && String(base.map) === target)
        if (hit) apply(series)
      })
    })
  }
  return option
}

// 地图默认开启 roam（拖拽平移 + 滚轮缩放）；已显式设置的不覆盖，
// timeline 各帧与 baseOption 同样补默认，帧切换后交互不失效。
export function applyDefaultRoam(option) {
  if (!option || typeof option !== 'object') return option
  const apply = entry => {
    if (!entry || typeof entry !== 'object') return
    if (entry.roam == null) entry.roam = true
  }
  const walk = layer => {
    if (!layer || typeof layer !== 'object') return
    seriesList(layer).forEach(series => {
      if (isMapSeries(series)) apply(series)
    })
    geoList(layer).forEach(apply)
    if (layer.baseOption) walk(layer.baseOption)
    if (Array.isArray(layer.options)) layer.options.forEach(walk)
  }
  walk(option)
  return option
}

export function lookupMapAsset(mapAssets, name) {
  if (!mapAssets || typeof mapAssets !== 'object') return null
  const direct = mapAssets[name]
  if (direct) return direct
  const key = normalizeMapKey(name)
  for (const [assetName, geojson] of Object.entries(mapAssets)) {
    if (normalizeMapKey(assetName) === key) return geojson
  }
  return null
}

// 按名称解析并注册地图：先查省级接口，未知名回落全国边界；
// 同名并发请求共享一次抓取，失败后允许重试。
export function createChartMapRegistrar({ fetchImpl, hasMap, registerMap, endpoint = MAP_ASSET_ENDPOINT }) {
  const geoCache = new Map()
  const pending = new Map()

  const register = (name, geojson) => {
    if (!geojson || geojson.type !== 'FeatureCollection') {
      throw new Error(`invalid map geojson for ${name}`)
    }
    registerMap(name, geojson)
    geoCache.set(normalizeMapKey(name), geojson)
    return geojson
  }

  const ensure = name => {
    const key = normalizeMapKey(name)
    if (geoCache.has(key)) return Promise.resolve(geoCache.get(key))
    if (pending.has(key)) return pending.get(key)
    const task = (async () => {
      let response = await fetchImpl(`${endpoint}?region=${encodeURIComponent(name)}`)
      if (response.status === 404) response = await fetchImpl(endpoint)
      if (!response.ok) throw new Error(`map asset request failed: HTTP ${response.status}`)
      const geojson = await response.json()
      return register(name, geojson)
    })()
    pending.set(key, task)
    const cleanup = () => pending.delete(key)
    task.then(cleanup, cleanup)
    return task
  }

  const lookup = name => geoCache.get(normalizeMapKey(name)) || null

  return { ensure, register, lookup }
}

// 渲染前准备：注册全部地图（优先快照内嵌 mapAssets）并按数据城市自适应视野。
// 任一地图解析失败不阻断其余渲染（ECharts 自身会对未注册地图告警）。
export async function prepareChartMapOption(option, { mapAssets, registrar } = {}) {
  if (!option || typeof option !== 'object') return option
  const names = collectMapNames(option)
  if (!names.length) return option
  applyDefaultRoam(option)
  normalizeMapSeriesData(option)
  for (const name of names) {
    let geojson = null
    const inline = lookupMapAsset(mapAssets, name)
    if (inline) {
      try {
        geojson = registrar?.register ? registrar.register(name, inline) : inline
      } catch {
        geojson = null
      }
    }
    if (!geojson && registrar?.ensure) {
      try {
        geojson = await registrar.ensure(name)
      } catch {
        geojson = null
      }
    }
    if (geojson) {
      canonicalizeMapSeriesNames(option, geojson, name)
      applyMapPointOverlays(option, geojson, name)
      const bounds = computeGeoBounds(geojson, collectMapCityNames(option, name))
      if (bounds) applyMapBounds(option, name, bounds)
    }
  }
  return option
}
