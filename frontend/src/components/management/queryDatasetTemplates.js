// 两份可直接预览的最小脱敏问数样例：合成冻结 ERA5 响应，不来自生产轨迹、C1 诊断或 3A 报告。
const WINDOW = {
  start_time: '2025-11-01T08:00:00+08:00',
  end_time: '2025-11-01T08:00:00+08:00',
}
const CASES = [{
  question: '查询泰州市、镇江市 2025-11-01 08 时的逐小时气温',
  params: { data_type: 'era5', cities: ['泰州市', '镇江市'], ...WINDOW },
  frozen_sources: [
    {
      data_type: 'era5', city: '泰州市', lat: 32.4558, lon: 119.9230,
      ...WINDOW, failure: null, data_source: 'era5_reanalysis',
      rows: [{
        time: '2025-11-01T08:00:00+08:00', temperature_2m: 16.0,
        relative_humidity_2m: 62.0, data_source: 'era5_reanalysis',
      }],
    },
    {
      data_type: 'era5', city: '镇江市', lat: 32.1878, lon: 119.4250,
      ...WINDOW, failure: null, data_source: 'era5_reanalysis', rows: [],
    },
  ],
  expected: {
    status: 'partial', success: true, kind: 'partial',
    record_count: 1, missing_cities: ['镇江市'],
  },
  expected_basis: '冻结响应：泰州 1 行、镇江零行，部分返回且缺失范围须显式传达',
  verification: 'deterministic',
  source_refs: ['脱敏示例：合成 ERA5 冻结响应'],
}]

export const QUERY_FEEDBACK_TEMPLATE = {
  stage: 'query_feedback',
  name: '脱敏问数反馈示例',
  cases: CASES,
}

export const QUERY_ANSWER_TEMPLATE = {
  stage: 'query_answer',
  name: '脱敏问数回答示例',
  cases: [{
    ...CASES[0],
    answer_source: 'synthetic',
    answer_variants: {
      legacy: {
        status: 'success',
        scope: { missing_cities: [], date: '2025-11-01', unit: 'degC' },
        key_figures: { record_count: 1 },
      },
      gap_communicated: {
        status: 'partial',
        scope: { missing_cities: ['镇江市'], date: '2025-11-01', unit: 'degC' },
        key_figures: { record_count: 1 },
      },
    },
  }],
}

export const TEMPLATE_FILE_NAMES = {
  query_feedback: 'query-feedback-template.json',
  query_answer: 'query-answer-template.json',
}

export function templateForStage(stage) {
  return stage === 'query_answer' ? QUERY_ANSWER_TEMPLATE : QUERY_FEEDBACK_TEMPLATE
}

export function serializeTemplate(stage) {
  return JSON.stringify(templateForStage(stage), null, 2)
}
