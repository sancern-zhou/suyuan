import asyncio
import json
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


def test_trace():
    reads = [dict(name='read_file', args={'path':'private'}, result={'status':'empty'})]*3
    rejected = dict(name=checks.SUBMIT, args={}, result={'status':'failed','success':False})
    timeout = dict(name=checks.SUBMIT, args={}, result={'status':'timeout','success':False})
    accepted = dict(name=checks.SUBMIT, args={}, result={'success':True,'data':{'review_id':'r','version':2}})
    execution = dict(status='failed', stop_reason='max_iterations')
    check, diag, _ = checks.process(reads+[rejected, timeout], True, execution, {}, None)
    assert diag['no_submit'] and diag['identical_call_repeats'] == 3
    assert diag['submit_rejections'] == diag['infra_error'] == 1
    assert check['iteration_limit_not_exhausted'] is False
    assert checks.process([],False,{}, {}, None)[0]['one_successful_submit'] is None
    calls = reads+[rejected,accepted]
    review = dict(review_id='r',version=2)
    ok, _, _ = checks.process(calls, True, {'status':'success'}, review, None)
    assert ok['one_successful_submit'] and ok['completion_matches_receipt']
    assert not checks.process(calls+reads, True, {'status':'success'}, review, None)[0]['one_successful_submit']
    review['version'] = 3
    assert not checks.process(calls, True, {'status':'success'}, review, None)[0]['completion_matches_receipt']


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


def test_trace_and_real_submission_contract():
    args = dict(event_type='疑似仪器故障', data_impact='无数据影响', residual_risk=False,
                compliance_explanation_result='无合规记录', summary='私密内容', advice='核查',
                work_order_content='核查', checks=[dict(name='小时',basis='数据')],
                narrative=dict(onset='2026-12-20T01:00:00', alarm='异常', cause='故障', impact='无'))
    receipt = dict(success=True, data=dict(review_id='r', version=2, ignored=False))
    messages = [dict(content=[dict(type='tool_use', id='call', name=checks.SUBMIT, input=args)]),
                dict(content=[dict(type='tool_result', tool_use_id='call', content=json.dumps(receipt))])]
    calls, complete = history.trace(messages)
    assert complete and not history.trace(messages[:1])[1]
    fields = [dict(key=k,value=args[k]) for k in ('event_type','data_impact','compliance_explanation_result')]
    fields.append(dict(key='suggested_level',value='P3'))
    review = dict(review_id='r', version=2, submission=dict(sections=[dict(fields=fields)]))
    _, _, accepted = checks.process(calls, complete, dict(status='success'), review, None)
    event = dict(event_start_time='2026-12-20T01:00:00')
    package = {'time_windows':{'event':{'start':event['event_start_time']}},'sources':{}}
    def evaluate():
        return checks.delivery(accepted, review, event, package, [checks.hour(event['event_start_time'])],
                             None, '有数据影响')
    states, details = evaluate()
    assert all(states.values()), states
    assert not details['rule_reference_agreement']
    assert '私密内容' not in json.dumps(details,ensure_ascii=False)
    fields[-1]['value'] = 'P0'
    args['narrative']['onset'] = '2026-12-20T01:12:00'
    states, _ = evaluate()
    assert not states['derived_level_matches'] and not states['narrative_time_valid']
    args.pop('residual_risk')
    assert evaluate()[0]['submission_contract'] is False


def test_posterior_signals_require_version_and_execution():
    item = dict(action='confirm', occurred_at='2026-12-20T02:00:00+08:00',
                data_impact=[dict(pollutant='PM10',start='2026-12-20T01:00:00')])
    review = dict(subject_id='e', version=2, operations=[item], data_impact=[])
    card = dict(event_id='e', execution_id='execution')
    row = dict(**card, completed_at='2026-12-20T01:30:00')
    outcomes = [dict(submitted_at='2026-12-21T01:00:00+08:00',work_order_code='private')]
    signals = history.feedback_for(review, card, outcomes, row)
    assert [s['strength'] for s in signals] == ['interval_revision', 'outcome']
    assert 'private' not in str(signals)
    card['execution_id'] = 'other'
    assert len(history.feedback_for(review, card, outcomes, row)) == 1
    review['version'] = None
    assert not history.feedback_for(review, card, outcomes, row)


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


def test_context_binding_and_provider_coverage(tmp_path):
    from app.services.context_trajectory import ContextTrajectoryStore, summarize_provider_request
    from app.services.model_trajectory import ModelTrajectoryStore
    from app.services.jiangsu_review_evaluation_context import context_quality
    steps = ContextTrajectoryStore(tmp_path / 'steps')
    models = ModelTrajectoryStore(tmp_path / 'models')
    sid, rid = 'private-session', 'private-run'
    step_id, request_id = [f'{i:020d}-{i:032x}' for i in (1, 2)]
    messages = [dict(content=[dict(type='tool_use', id='private-call', name='read_file', input={})]),
                dict(content=[dict(type='tool_result', tool_use_id='private-call', content='private-data')])]
    calls, _ = history.trace(messages)
    events = [dict(type='tool_use', tool_call_id='private-call'),
              dict(type='assembly', layers=[dict(name='long_term_memory',content_sha256='a'*64)]),
              dict(type='compaction_finished'),
              dict(type='model_call', source='main', request_id=request_id)]
    step = dict(step_id=step_id, session_id=sid, run_id=rid, events=events)
    steps.write(step)
    request = {'messages':messages}
    model = dict(request_id=request_id, session_id=sid, root_session_id=sid, run_id=rid,
                 context_step_id=step_id, source='main', status='completed', request=request,
                 response={'usage':{'input_tokens':11, 'output_tokens':4}},
                 provider_requests=[summarize_provider_request(request)])

    def assess():
        models.write(model)
        return context_quality(sid, calls, steps=steps, models=models)

    states, info = assess()
    assert all(states.values()) and info['usage']['input_tokens'] == 11
    assert info['compactions'] == 1 and info['memory_layer_refs'] == ['a'*64]
    assert 'private' not in str(info)
    messages[-1]['content'][0]['content'] = 'changed'
    assert assess()[0]['tool_result_matches_session'] is False
    model['provider_requests'] = [summarize_provider_request({'messages':[]})]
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
