import asyncio
import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from types import SimpleNamespace

import pytest

from app.agent.evaluation import EvaluationStore
from app.services import jiangsu_review_evaluation as service
from app.services import jiangsu_review_evaluation_checks as checks
from app.services import jiangsu_review_evaluation_history as history
from app.services import jiangsu_review_evaluation_report as reports
from app.services.jiangsu_smart_event_store import write_package_dir


@pytest.fixture
def store(tmp_path):
    return EvaluationStore(tmp_path / 'evaluations', 'jiangsu-ops', 'admin')


def fixture_case(i):
    return dict(id=checks.digest(i), refs={'event':checks.digest(i//2), 'execution':checks.digest(i)},
                feedback=[dict(action='reject', strength='rejection', at='2026-12-22T12:00:00+08:00')],
                observations={'input':[{'clue_ids_bound':False}, {'deviation_alarm':True}],
                              'process':[{'one_successful_submit':None, 'submission_contract':True}, {}]})


def tool_use(uid, name, args=None, *, iteration=1, timestamp=None):
    return dict(msg_type='tool_use', content=f'调用工具: {name}', timestamp=timestamp,
                data=dict(tool_use_id=uid, tool_name=name, input=args or {}, iteration=iteration))


def tool_result(uid, name, result, *, is_error=False, timestamp=None):
    return dict(msg_type='tool_result', content='工具结果', timestamp=timestamp,
                data=dict(tool_use_id=uid, tool_name=name, result=result, is_error=is_error))


def read_receipt(content='正文'):
    return dict(status='success', success=True, summary='读取成功: a.txt',
                data=dict(type='text', format='txt', content=content, size=len(content), total_lines=1,
                          is_truncated=False),
                llm_resume=dict(content_preview=content),
                metadata=dict(tool_name='read_file',
                              read_state=dict(path='a.txt', content=content, content_stripped_for_llm=False)))


def submit_receipt(review_id='r', version=2, ignored=None):
    return dict(success=True, status='pending_review', summary='已提交人工审核',
                data=dict(review_id=review_id, version=version, suggested_level='P3', level_basis='依据',
                          ignored=list(ignored or [])))


ARGS = dict(event_type='疑似仪器故障', data_impact='无数据影响', residual_risk=False,
            compliance_explanation_result='无合规记录', summary='摘要', advice='核查',
            work_order_content='核查', checks=[dict(name='小时', basis='数据')],
            narrative=dict(onset='2026-12-20T01:00:00', alarm='异常', cause='故障', impact='无'))


def fields_for(args, level='P3'):
    return dict(event_type=args['event_type'], data_impact=args['data_impact'], suggested_level=level,
                compliance_explanation_result=args['compliance_explanation_result'])


def review_record(review_id, version, subject, *, operations=(), fields=None, execution_id='exec'):
    fields = fields_for(ARGS) if fields is None else fields
    return dict(review_id=review_id, version=version, execution_id=execution_id, event_id=subject,
                subject_id=subject, data_impact=[], history=[], operations=list(operations),
                submission=dict(sections=[dict(title='事件结论',
                                              fields=[dict(key=k, value=v) for k, v in fields.items()])]))


def test_history_and_pairing(store, monkeypatch, tmp_path):
    monkeypatch.setattr('app.utils.path_config.get_data_registry', lambda: tmp_path)
    monkeypatch.setattr(history, 'history', lambda: iter([fixture_case(i) for i in range(12)]))
    async def progress(percent):
        pass
    job = SimpleNamespace(project_id=store.project_id, owner_id=store.owner_id, request={'operation':'event_checks'})
    first = asyncio.run(service.run_evaluation_job(job, progress))
    baseline = first['report_id']
    info = reports.report(store, baseline)
    assert info['layer_codes'] == {'input':'L1', 'process':'L2'}
    assert set(info['layers']) == {'input', 'process'}
    assert info['layers']['process']['checks']['process.submission_contract']['passed'] == 12
    assert info['total'] == 12 and info['distinct_events'] == 6
    assert info['deviation_alarm_count'] == 12
    assert info['layers']['process']['coverage'] == 0
    assert info['layers']['input']['checks']['input.clue_ids_bound']['fail'] == 12
    monkeypatch.setattr(history, 'history', lambda: pytest.fail('重评分不得读取线上历史'))
    job.request['baseline'] = baseline
    rerun = asyncio.run(service.run_evaluation_job(job, progress))
    diff = reports.report(store, rerun['report_id'])['layers']
    assert diff['input']['comparison']['paired_count'] == 12
    assert diff['process']['comparison']['paired_count'] == 0
    assert 'feedback' not in json.dumps(reports.dataset(store, first['dataset_id']))
    assert len(reports.bundles(store, baseline, 0, 10)) == 10


def test_external(store, tmp_path):
    key = reports.freeze(store, [fixture_case(1), fixture_case(1)])
    rid = reports.run(store, key)
    bundle, = reports.bundles(store, rid, 0, 10)
    assert len(bundle['posterior_feedback']) == 1
    # 冻结集里没有路径级字段的轨迹：新增汇总记 0 / None，不报错
    summary = reports.report(store, rid)['read_diagnostics']
    assert summary['repeated_paths_no_submit'] == 0 and summary['reread_share_median'] is None
    assert reports.report(store, rid)['snapshot_sources'] == {'unobserved': 1}
    changed = fixture_case(1)
    changed['feedback'][0]['at'] = '2026-12-23T12:00:00+08:00'
    assert reports.freeze(store, [changed]) == key
    assert reports.bundles(store, rid, 0, 10) == [bundle]
    verdict = reports.Verdict(review_id='v1', bundle_id=bundle['bundle_id'], reviewer_id='external',
        model_id='test', rubric_version=reports.RUBRIC, reviewed_at='2026-12-23T10:00:00Z', status='scored',
        checks={'input':'fail','process':'pass','result':'pass'}, first_failure_stage='input',
        evidence_refs=['input.clue_ids_bound'], counter_refs=[], conflicts_with_checks=False,
        conflicts_with_feedback=False, recommendation='review')
    vid = reports.import_verdict(store, verdict)
    assert store.get('js_event_verdict', vid)['evaluator']['method'] == 'agent'
    assert vid == reports.import_verdict(store, verdict)
    for field, value in [('rubric_version','wrong'), ('evidence_refs',['raw_path'])]:
        with pytest.raises(ValueError):
            reports.import_verdict(store, verdict.model_copy(update={field:value}))
    with pytest.raises(FileNotFoundError):
        reports.report(EvaluationStore(store.root, store.project_id, 'another'), rid)
    with pytest.raises(ValueError):
        reports.report(EvaluationStore(store.root, 'another', store.owner_id), rid)


def test_bad_scorer_and_version(store, monkeypatch):
    key = reports.freeze(store, [fixture_case(0)])
    monkeypatch.setattr(checks, 'score', lambda *args: 1/0)
    info = reports.report(store, reports.run(store,key))
    assert info['layers']['input']['counts']['failed'] == 1
    monkeypatch.setattr(checks, 'VERSION', 'different-version')
    with pytest.raises(ValueError):
        reports.run(store, key)


def test_trace_reads_structured_message_data():
    messages = [
        dict(msg_type='user', content='完成本次江苏智能事件研判', data=None, timestamp=None),
        tool_use('call-1', 'read_file', {'path': 'a.txt'}, iteration=1),
        tool_result('call-1', 'read_file', read_receipt('正文')),
        tool_use('call-2', checks.SUBMIT, {'event_type': '疑似仪器故障'}, iteration=2),
        tool_result('call-2', checks.SUBMIT, submit_receipt()),
    ]
    calls, complete = history.trace(messages)
    assert complete and [c['name'] for c in calls] == ['read_file', checks.SUBMIT]
    assert calls[0]['args'] == {'path': 'a.txt'} and calls[0]['iteration'] == 1
    assert calls[0]['result']['data']['content'] == '正文'
    assert calls[1]['result']['success'] is True and calls[1]['result']['data']['review_id'] == 'r'
    assert not history.trace(messages[:4])[1]  # 缺结果
    assert not history.trace([tool_use('x', 'read_file'), tool_use('x', 'read_file')])[1]  # 重复调用 ID
    assert not history.trace([dict(msg_type='tool_use', content='调用工具: read_file', data=None)])[1]


def test_process_rules_on_real_receipts(tmp_path):
    calls, complete = history.trace([
        tool_use('c1', 'read_file', {'path': 'a.txt'}),
        tool_result('c1', 'read_file', read_receipt()),
        tool_use('c2', checks.SUBMIT, {}, iteration=40),
        tool_result('c2', checks.SUBMIT, submit_receipt(version=1, ignored=['analysis'])),
    ])
    review = dict(review_id='r', version=1)
    states, diag, final = checks.process(calls, complete, dict(status='success'), review, None)
    assert final is not None
    assert states['one_successful_submit'] and states['completion_matches_receipt']
    assert states['no_side_effect_tool'] and states['submit_tool_allowed']
    assert states['iteration_limit_not_exhausted'] and diag['iteration_peak'] == 40
    assert diag['submit_with_ignored_fields'] == 1  # ignored 字段名单不代表未受理
    # 人工确认会让记录 version +1；按提交版本核对回执
    bumped = checks.process(calls, complete, dict(status='success'),
                            dict(review_id='r', version=2, submitted_version=1), None)
    assert bumped[2] is not None and bumped[0]['completion_matches_receipt']
    stale = checks.process(calls, complete, dict(status='success'), dict(review_id='r', version=2), None)
    assert stale[0]['completion_matches_receipt'] is False and stale[2] is None
    # 迭代上限 120：跑满且未提交为 fail，提前结束为未耗尽
    stuck = [dict(name='read_file', args={'path': 'a.txt'}, result=read_receipt(), ref='x', timestamp=None,
                  iteration=120)]
    out, diag, _ = checks.process(stuck, True, dict(status='failed'), {}, None)
    assert out['iteration_limit_not_exhausted'] is False and diag['iteration_limit_exhausted'] is True
    out, diag, _ = checks.process([{**stuck[0], 'iteration': 12}], True, dict(status='failed'), {}, None)
    assert out['iteration_limit_not_exhausted'] is True and out['one_successful_submit'] is False
    assert out['completion_matches_receipt'] is False and out['no_side_effect_tool'] is True
    wrong = [{**stuck[0], 'name': 'submit_task_review'}, {**stuck[0], 'name': 'call_sub_agent', 'iteration': 2}]
    out, _, _ = checks.process(wrong, True, dict(status='failed'), {}, None)
    assert out['submit_tool_allowed'] is False and out['no_side_effect_tool'] is False
    # 首读：入口 / 增量简报 / 其他
    entry = tmp_path / 'digest-00-index.txt'
    brief = tmp_path / 'rounds' / 'abc' / ('a' * 32 + '.txt')
    for path, expected, kind in ((entry, True, 'entry'), (brief, False, 'round_brief')):
        reads = [dict(name='read_file', args={'path': str(path)}, result=read_receipt(), ref='r', timestamp=None,
                      iteration=1)]
        out, diag, _ = checks.process(reads, True, dict(status='failed'), {}, entry)
        assert out['first_read_is_entry'] is expected and diag['first_read_kind'] == kind


def _monitoring_package(hours, status='success'):
    return dict(event_id='e', collected_at='2026-12-20T15:00:00+08:00',
                profile={'fetch': ['weather', 'instrument_status']},
                required_sources=['weather', 'instrument_status'],
                sources={'weather': {'status': 'partial', 'summary': '22/24 小时'},
                         'instrument_status': {'status': 'skipped', 'reason': '未确定目标污染物，未抓取仪器状态。'},
                         'monitoring': {'status': status, 'record_count': 240, 'data': {'station_hour': {'data': [
                             {'timePoint': h} for h in hours]}}}},
                time_windows={'hour': {'start': '2026-12-20T10:00:00', 'end': '2026-12-20T14:00:00'}})


def test_inputs_source_states_and_monitoring_lag():
    event = dict(event_id='e', clue_tags=[dict(tag_id='t1', tag_name='仪器状态超上下限报警',
                                               tag_category='报警', tag_source='平台')])
    attrs = dict(smart_event_id='e', clue_type='仪器状态超上下限报警',
                 evidence_package_id='2026-12-20T15:00:00+08:00')
    binding = dict(references=True, stable=True, digest='x', bound=True)

    def evaluate(package, event_value=event, attrs_value=attrs):
        card = dict(event_id='e', input_clue_ids=['t1'], input_evidence_facts=checks.evidence_facts(package))
        return checks.inputs(attrs_value, event_value, card, package, dict(subject_id='e'),
                             binding, {'raw_event': 'e'}, collected_at=package['collected_at'])

    package = _monitoring_package(['2026-12-20 10:00', '2026-12-20 12:00',
                                   '2026-12-20 13:00', '2026-12-20 14:00'])
    out, info, hours = evaluate(package)
    assert out['required_sources_present'] is True  # 按条件跳过且有说明
    # 采集成功取到了平台现有数据：缺口（11 点，早于 15-2=13 点）只作诊断，不判失败
    assert out['monitoring_window_coverage'] is True
    assert info['gaps'] == ['2026-12-20 11:00:00'] and info['pending_hours'] == []
    assert out['clue_ids_bound'] is True and out['claimed_snapshot_stable'] is True
    assert out['event_identity_match'] is True and out['dispatch_snapshot_bound'] is True
    # 尾部未发布小时记 pending，不混入成熟缺口
    out2, info2, _ = evaluate(_monitoring_package(['2026-12-20 10:00', '2026-12-20 11:00',
                                                   '2026-12-20 12:00', '2026-12-20 13:00']))
    assert out2['monitoring_window_coverage'] is True and info2['gaps'] == [] \
        and info2['pending_hours'] == ['2026-12-20 14:00:00']
    # 监测源 empty / 无小时数据 → 无法判定
    assert evaluate(_monitoring_package([], 'empty'))[0]['monitoring_window_coverage'] is None
    assert evaluate(_monitoring_package([], 'success'))[0]['monitoring_window_coverage'] is None
    # 跳过但无说明 → 必需来源缺失
    bare = _monitoring_package(['2026-12-20 10:00', '2026-12-20 11:00', '2026-12-20 12:00',
                                '2026-12-20 13:00', '2026-12-20 14:00'])
    bare['sources']['instrument_status'] = {'status': 'skipped'}
    assert evaluate(bare)[0]['required_sources_present'] is False
    # 主线索被偏差报警占用 → fail；之后新增的合规线索不回算为派发不一致
    compliant = dict(tag_id='c1', tag_name='偏差报警', tag_category='合规', tag_source='合规记录')
    full = _monitoring_package(['2026-12-20 10:00', '2026-12-20 11:00', '2026-12-20 12:00',
                                '2026-12-20 13:00', '2026-12-20 14:00'])
    out3, info3, _ = evaluate(full, {'event_id': 'e', 'clue_tags': [compliant]},
                              {**attrs, 'clue_type': '偏差报警'})
    assert out3['clue_ids_bound'] is False and info3['deviation_alarm'] is True
    grown = {'event_id': 'e', 'clue_tags': event['clue_tags'] + [compliant]}
    assert evaluate(full, grown)[0]['clue_ids_bound'] is True


def test_delivery_drift_is_unknown_not_fail():
    event = dict(event_start_time='2026-12-20T01:00:00')
    package = {'time_windows': {'event': {'start': event['event_start_time']}}, 'sources': {}}
    hours = [checks.hour(event['event_start_time'])]
    review = review_record('r', 2, 'alarm:1')
    final = dict(name=checks.SUBMIT, args=ARGS, result=submit_receipt(), ref='s', timestamp=None, iteration=2)
    states, details = checks.delivery(final, review, event, package, hours, None, '有数据影响')
    assert all(states[k] is True for k in checks.DELIVERY_CHECKS[1:]), states
    assert details['rule_reference_agreement'] is False
    # 规则表变化导致重算等级不同：记 unknown 留漂移诊断
    drifted = review_record('r', 2, 'alarm:1', fields=fields_for(ARGS, 'P0'))
    states, details = checks.delivery(final, drifted, event, package, hours, None, '有数据影响')
    assert states['derived_level_matches'] is None and details['level_drift'] == {'stored': 'P0', 'recomputed': 'P3'}
    # 叙述时间不在整点：仍是确定失败
    off = {**ARGS, 'narrative': {**ARGS['narrative'], 'onset': '2026-12-20T01:12:00'}}
    states, _ = checks.delivery({**final, 'args': off}, review, event, package, hours, None, '有数据影响')
    assert states['narrative_time_valid'] is False and states['internal_fields_consistent'] is False
    # 按现行模型校验失败（旧契约字段）：unknown 留诊断
    legacy = {k: v for k, v in ARGS.items() if k != 'residual_risk'}
    states, details = checks.delivery({**final, 'args': legacy}, review, event, package, hours, None, '有数据影响')
    assert states['submission_contract'] is None and details['contract_drift']
    # 在场记录与结论冲突：受理时已复核，事后只记 unknown + 诊断
    door_pkg = {'event_id': 'e', 'time_windows': {'event': {'start': '2026-12-20T01:00:00', 'end': '2026-12-20T01:00:00'}},
                'sources': {'door': {'status': 'success',
                                     'data': {'list': [dict(eventTime='2026-12-20 00:30:00',
                                                            personName='张三', eventName='刷卡')]}}}}
    states, details = checks.delivery(final, review, event, door_pkg, hours, None, '有数据影响')
    assert states['onsite_compliance_consistency'] is None and details['onsite_conflict'] is True
    assert all(v is None for v in checks.delivery(None, review, event, package, hours, None, None)[0].values())


def test_immutable_package_and_redaction(tmp_path):
    event = 'private-event'
    folder = tmp_path / 'events' / sha256(event.encode()).hexdigest()[:24]
    pkg = dict(event_id=event, collected_at='v1', profile={'fetch':['weather','door']},
               required_sources=['weather','door'], sources={'weather':{'status':'partial','summary':'private'},
                                                            'door':{'status':'empty','data':[]}})
    path = write_package_dir(folder, pkg)
    attrs = dict(evidence_package_path=str(path), smart_event_dispatch_token='secret',
                 smart_event_task_id='t', clue_type='偏差报警', evidence_package_id='v1')
    row = dict(execution_id='e', event_id=event, session_id='s', status='failed', data={'event_attributes':attrs})
    card = dict(event_id=event, input_evidence_signature=checks.evidence_signature(pkg))
    case = history.observe(row, {('t','secret'):card}, [], [], tmp_path)
    assert set(case['observations']) == {'input','process'}
    assert case['observations']['process'][0]['derived_level_matches'] is None
    assert case['observations']['input'][0]['tool_result_at_send'] is None
    assert 'private' not in json.dumps(case) and 'secret' not in json.dumps(case)
    inp, facts = case['observations']['input']
    assert inp['evidence_signature_matches'] is True
    card['input_evidence_signature'] = 'wrong'
    changed = history.observe(row, {('t','secret'):card}, [], [], tmp_path)
    assert changed['observations']['input'][0]['evidence_signature_matches'] is False
    assert inp['clue_ids_bound'] is False and inp['required_sources_present'] is True
    assert facts['sources']['weather']['status'] == 'partial'
    assert inp['dispatch_snapshot_bound']
    path.write_text(path.read_text(encoding='utf8').replace('v1','v2'), encoding='utf8')
    assert history.package_for(tmp_path,event,attrs,{}, {})[1]['stable'] is False
    assert history.package_for(tmp_path,'other',attrs,{}, {})[1]['bound'] is False
    # 结构异常不是“引用无效”的确定失败
    bad = dict(attrs, evidence_package_path=str(path))
    broken = tmp_path / 'events' / sha256(event.encode()).hexdigest()[:24] / 'evidence-broken'
    broken.mkdir(parents=True)
    (broken / 'index.json').write_text(json.dumps({'event_id': event, 'sources': 'not-a-dict'}), encoding='utf8')
    assert history.package_for(tmp_path, event, {**bad, 'evidence_package_path': str(broken / 'index.json')}, {}, {})[1] \
        == {'bound': None, 'references': None, 'error': 'AttributeError'}
    (broken / 'index.json').write_text('{not json', encoding='utf8')
    assert history.package_for(tmp_path, event, {**bad, 'evidence_package_path': str(broken / 'index.json')}, {}, {})[1]['references'] is False


def test_observe_claim_snapshot_and_decision_version(tmp_path):
    event = 'alarm:191999'
    messages = [tool_use('c1', 'read_file', {'path': 'a.txt'}),
                tool_result('c1', 'read_file', read_receipt()),
                tool_use('c2', checks.SUBMIT, ARGS, iteration=3),
                tool_result('c2', checks.SUBMIT, submit_receipt(review_id='review_x', version=1))]
    review = review_record('review_x', 2, event, execution_id='exec-1',
                           operations=[dict(action='confirm', occurred_at='2026-12-20T03:00:00+08:00')])
    row = dict(execution_id='exec-1', event_id=event, session_id='sess', status='success', duration_seconds=12.5,
               completed_at=datetime(2026, 12, 20, 2, 0, tzinfo=timezone(timedelta(hours=8))),
               data=dict(event_attributes=dict(smart_event_id=event, smart_event_task_id='task-1',
                                               smart_event_dispatch_token='tok', clue_type=ARGS['event_type'])))
    card = dict(task_id='task-1', dispatch_token='tok', event_id=event, execution_id='exec-1',
                input_clue_ids=['tag-1'], input_evidence_signature=None)
    claim = SimpleNamespace(execution_id='exec-1', event_snapshot=dict(event_id=event, payload=dict(
        smart_event=dict(event_id=event, event_start_time='2026-12-20T01:00:00',
                         clue_tags=[dict(tag_id='tag-1', tag_name=ARGS['event_type'],
                                         tag_category='报警', tag_source='平台')]),
        continuity_context=None)))
    case = history.observe(row, {('task-1', 'tok'): card}, [review], messages, tmp_path, (), claim=claim)
    inp, facts = case['observations']['input']
    proc, diag = case['observations']['process']
    assert facts['event_source'] == 'claim' and facts['card_bound'] is True
    assert inp['event_identity_match'] is True and inp['clue_ids_bound'] is True
    assert proc['completion_matches_receipt'] is True and proc['one_successful_submit'] is True
    assert proc['first_read_is_entry'] is None  # 无证据包/入口，不臆断
    assert case['refs']['version'] == 1  # 提交版本不随人工确认 +1
    assert case['id'] == checks.digest([checks.digest('review_x'), 1])
    assert [s['action'] for s in case['feedback']] == ['confirm']
    # 当前表已有同名线索也不能作为当轮快照。
    other = history.observe(row, {('task-1', 'tok'): card}, [review], messages, tmp_path, (),
                            claim=SimpleNamespace(execution_id='exec-2', event_snapshot={}),
                            event=dict(event_id=event, event_start_time='2026-12-20T01:00:00',
                                       clue_tags=[dict(tag_id='tag-1', tag_name=ARGS['event_type'],
                                                       tag_category='报警', tag_source='平台')]))
    assert other['observations']['input'][1]['event_source'] == 'missing'
    assert other['observations']['input'][0]['clue_ids_bound'] is None
    assert other['observations']['input'][0]['event_identity_match'] is True


def test_frozen_dispatch_survives_retry(tmp_path):
    from app.services.jiangsu_smart_event_store import freeze_dispatch, read_dispatch
    event = dict(event_id='e', clue_tags=[dict(tag_id='1', tag_name='断数报警')])
    payload = dict(smart_event=event, evidence_package_path='original', historical_comparison='private')
    card = dict(task_id='task', event_id='e', dispatch_token='a', input_clue_ids=['1'])
    attrs = dict(smart_event_task_id='task', smart_event_dispatch_token='a',
                 evidence_package_path='original', clue_type='断数报警',
                 dispatch_snapshot_sha256=freeze_dispatch(tmp_path, card, payload))
    card.update(dispatch_token='b', input_clue_ids=['2'])
    event['clue_tags'] = []
    freeze_dispatch(tmp_path, card, payload)
    row = dict(data=dict(event_attributes=attrs), event_id='e', execution_id='exec', session_id='s', status='failed')
    observed = history.observe(row, {('task','b'):card}, [], [], tmp_path, event=event)
    inp, facts = observed['observations']['input']
    assert facts['event_source'] == 'archive' and inp['clue_ids_bound']
    assert 'private' not in str(read_dispatch(tmp_path,'e',attrs))
    with pytest.raises(ValueError):
        read_dispatch(tmp_path,'e',dict(attrs, smart_event_dispatch_token='b'))


def test_outage_bounds():
    at = checks.hour
    hours = [at('2026-12-20T08:00:00'), at('2026-12-20T09:00:00')]
    missing = [at('2026-12-20T10:00:00')]
    event = dict(primary_clue_tag='断数报警', event_start_time='2026-12-20T10:00:00')
    assert checks._time_in_window(missing, hours, event, {})
    assert not checks._time_in_window(missing, hours, dict(event, primary_clue_tag='仪器报警'), {})
    assert not checks._time_in_window([at('2026-12-20T11:00:00')], hours, event, {})
    assert checks._time_in_window(missing, [], event, {}) is None


def test_repeated_reads_distinguish_pages_stubs_and_missing_traces():
    calls = [dict(name='read_file', args={'path':path,'offset':offset},
                  result={'success':True,'data':{'file_unchanged':i == 3}})
             for i,(path,offset) in enumerate([('a',0),('b',0),('a',0),('b',0),('b',20)])]
    _, diag, _ = checks.process(calls, True, {'status':'failed'}, {}, None)
    assert diag['distinct_read_pages'] == 3 and diag['repeated_read_pages'] == 2
    assert diag['longest_repeat_streak'] == 2 and diag['unchanged_read_results'] == 1
    assert diag['read_only_no_submit']
    assert checks.process(calls, False, {}, {}, None)[1]['read_only_no_submit'] is None


def test_read_diagnostics_see_window_shifts_and_redundant_lines():
    # 换窗口重读同一文件时页键不同：页级只认得出 2 次原参数重读，路径级认得出 3 次重读。
    def read(path, offset, limit, data):
        return dict(name='read_file', args={'path': path, 'offset': offset, 'limit': limit},
                    result={'success': True, 'data': data})
    calls = [read('a', 0, 100, {'line_range': [1, 100]}), read('b', 0, 100, {'line_range': [1, 100]}),
             read('a', 50, 100, {'line_range': [51, 150]}), read('a', 0, 100, {'line_range': [1, 100]}),
             # 内容被截成预览时按实际可见行计；未变化存根不重复计行
             read('c', 0, 100, {'line_range': [1, 100], 'visible_line_range': [1, 20]}),
             read('b', 0, 100, {'file_unchanged': True, 'line_range': [1, 100]})]
    diag = checks.process(calls, True, {'status': 'failed'}, {}, None)[1]
    assert diag['repeated_read_pages'] == 2 and diag['distinct_read_pages'] == 4
    assert diag['repeated_read_paths'] == 3 and diag['distinct_read_paths'] == 3
    assert diag['longest_reread_streak'] == 2 and diag['max_reads_single_path'] == 3
    assert (diag['read_lines_delivered'], diag['read_lines_unique'], diag['read_lines_redundant']) == (420, 270, 150)


def test_restart_only_allows_new_same_day_delta():
    from app.services.jiangsu_smart_event_automation import auto_dispatch_eligible, parse_time
    watermark = parse_time('2026-12-24T14:51:00+08:00')
    event = dict(event_start_time='2026-12-24T08:00:00+08:00',
                 ai_judgment=dict(execution_id='e', final_response='已提交'),
                 pending_delta=dict(clue_ids=['new'], updated_at='2026-12-24T15:07:00+08:00'))
    assert auto_dispatch_eligible(event, watermark)
    assert not auto_dispatch_eligible(dict(event, ai_judgment={}), watermark)
    assert not auto_dispatch_eligible(dict(event, event_start_time='2026-12-23T08:00:00+08:00'), watermark)
    assert not auto_dispatch_eligible(event, parse_time('2026-12-24T16:55:00+08:00'))


def test_context_binding_and_provider_coverage(tmp_path):
    from app.services.context_trajectory import ContextTrajectoryStore, summarize_provider_request
    from app.services.model_trajectory import ModelTrajectoryStore
    from app.services.jiangsu_review_evaluation_context import context_quality
    steps = ContextTrajectoryStore(tmp_path / 'steps')
    models = ModelTrajectoryStore(tmp_path / 'models')
    sid, rid = 'private-session', 'private-run'
    step_id, request_id = [f'{i:020d}-{i:032x}' for i in (1, 2)]
    receipt = read_receipt('private-data')
    calls, _ = history.trace([tool_use('private-call', 'read_file', {}),
                              tool_result('private-call', 'read_file', receipt)])
    events = [dict(type='tool_use', tool_call_id='private-call'),
              dict(type='assembly', layers=[dict(name='long_term_memory', content_sha256='a' * 64)]),
              dict(type='compaction_finished'),
              dict(type='model_call', source='main', request_id=request_id)]
    step = dict(step_id=step_id, session_id=sid, run_id=rid, events=events)
    steps.write(step)
    sent = json.dumps(receipt, ensure_ascii=False)
    request = {'messages': [
        {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'private-call', 'name': 'read_file', 'input': {}}]},
        {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'private-call', 'content': sent}]}]}
    model = dict(request_id=request_id, session_id=sid, root_session_id=sid, run_id=rid,
                 context_step_id=step_id, source='main', status='completed', request=request,
                 response={'usage': {'input_tokens': 11, 'output_tokens': 4}},
                 provider_requests=[summarize_provider_request(request)])

    def assess():
        models.write(model)
        return context_quality(sid, calls, steps=steps, models=models)

    states, info = assess()
    assert all(v is True for v in states.values()) and info['usage']['input_tokens'] == 11
    assert info['compactions'] == 1 and info['memory_layer_refs'] == ['a' * 64]
    assert 'private' not in str(info)
    # 发送前只剥离 read_state.content（运行时行为），仍视为同一份结果
    stripped = json.loads(sent)
    stripped['metadata']['read_state'].update(content='', content_stripped_for_llm=True)
    request['messages'][1]['content'][0]['content'] = json.dumps(stripped, ensure_ascii=False)
    assert assess()[0]['tool_result_matches_session'] is True
    changed = json.loads(sent)
    changed['data']['content'] = 'changed'
    request['messages'][1]['content'][0]['content'] = json.dumps(changed, ensure_ascii=False)
    assert assess()[0]['tool_result_matches_session'] is False
    request['messages'][1]['content'][0]['content'] = json.dumps(dict(tool_result_truncated=True, note='过长'))
    states, info = assess()
    assert states['tool_result_matches_session'] is True and info['truncated_refs']
    # 上下文压缩把超长序列化结果截断并追加标记：记截断不算不一致
    request['messages'][1]['content'][0]['content'] = sent[:200] + '... [已截断，原始长度: 9999 字符]'
    states, info = assess()
    assert states['tool_result_matches_session'] is True and info['truncated_refs']
    request['messages'][1]['content'][0]['content'] = sent
    model['provider_requests'] = [summarize_provider_request({'messages': []})]
    assert assess()[0]['tool_result_at_send'] is False
    model['provider_requests'][0]['tool_result_count'] = 65
    assert assess()[0]['tool_result_at_send'] is None
    model['run_id'] = 'other'
    assert all(s is None for s in assess()[0].values())
    model['run_id'] = rid
    steps.write(dict(step, step_id=f'{3:020d}-{3:032x}', run_id='other'))
    assert all(s is None for s in assess()[0].values())


def test_l2_delivery_failures_are_separate_from_process():
    flags = {'first_read_is_entry':True, 'derived_level_matches':False}
    assert checks.score('process', flags, {}, {}).details['first_failure_stage'] == 'delivery'
    flags['first_read_is_entry'] = False
    assert checks.score('process', flags, {}, {}).details['first_failure_stage'] == 'process'


def test_admin_http_isolation(store, monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import jiangsu_review_evaluation_routes as routes
    api = FastAPI()
    api.include_router(routes.router)
    monkeypatch.setattr(routes, 'get_data_registry', lambda: tmp_path)
    user = SimpleNamespace(id='admin')
    api.dependency_overrides[routes.require_admin_user] = lambda: user
    rid = reports.run(store, reports.freeze(store, [fixture_case(1)]))
    url = '/api/jiangsu/review-evaluation/event-checks/' + rid
    with TestClient(api) as client:
        assert client.get(url).json()['total'] == 1
        assert len(client.get(url + '/bundles').json()['items']) == 1
        assert client.get(url + '/bundles?limit=21').status_code == 422
        user.id = 'another'
        assert client.get(url).status_code == 404
