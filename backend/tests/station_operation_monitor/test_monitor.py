from datetime import datetime,timedelta

import pytest

from app.services.station_operation_monitor.core import POLLUTANTS, MonitorStore, hour_key, hours, local_time, normalize, parse_value
from app.services.station_operation_monitor.runtime import collect, generate_report


BASE=local_time('2026-10-06T10:00:00')
ROSTER=[{'code':'A','name':'一站','city':'测试市','type':'国控','confirmed':True,'active':True},
        {'code':'B','name':'二站','city':'测试市','type':'省控','confirmed':True,'active':True},
        {'code':'OLD','name':'旧站','city':'测试市','type':'国控'}]


def rows(start,end,codes=('A','B'),missing=()):
    # Healthy hourly records: complete values, no quality/maintenance flags.
    return [{'code':code,'timePoint':hour,'sO2':'7','nO2':'0','pM10':'11',
             'co':'0.4','o3':'30','pM2_5':'8'} for code in codes for hour in hours(start,end)
            if (code,hour) not in missing]


def ingest(store,start,end,records,source='primary',observed=None,**kwargs):
    store.ingest(source=source,city='测试市',start=start,end=end,records=records,
                 observed_at=observed or end+timedelta(minutes=30),**kwargs)


def report(store,end):
    return store.report(end,national_sources=['primary','secondary'],provincial_source='primary')


def test_hour_grid_and_quality_flags():
    assert len(list(hours(BASE,BASE+timedelta(days=1))))==24
    assert parse_value('7(H)')==(7,'H')
    assert parse_value('0')==(0,None)
    assert parse_value('-99')[0] is None
    assert parse_value('—')[0] is None
    flagged=dict(rows(BASE,BASE+timedelta(hours=1))[0])
    flagged.update({'sO2':'7(H)','pM10':'11(Re)'})
    r=normalize(flagged)
    assert r['present'] and not r['quality_complete']
    assert r['marks']['sO2']=='H' and r['marks']['pM10']=='Re'


def test_failure_does_not_create_offline_and_old_stations_not_active(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    ingest(store,BASE,end,rows(BASE,end))
    ingest(store,BASE,end,[],success=False,detail='timeout')
    r=report(store,end)
    assert not r['entries']
    assert not r['report_ready']
    assert [s['code'] for s in r['unverified_stations']]==['OLD']


def test_recovered_gap_leaves_tracking_without_backfill(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    missing_hours=list(hours(BASE,BASE+timedelta(hours=5)))
    absent={('A',h) for h in missing_hours}
    end=BASE+timedelta(days=1)
    ingest(store,BASE,end,rows(BASE,end,missing=absent))
    entry=report(store,end)['entries'][0]
    assert entry['affected_hours']==5 and entry['recovered']
    assert entry['backfill_status']=='待回补'
    # Recovery alone closes tracking; pending backfill must not extend it.
    next_end=end+timedelta(days=2)
    assert report(store,next_end)['entries']==[]
    # A late backfill must not resurrect the closed incident either.
    ingest(store,BASE,end,rows(BASE,end,codes=('A',)),source='secondary',station_types=['国控'],
           observed=next_end+timedelta(minutes=30))
    assert report(store,next_end)['entries']==[]


def test_either_source_must_fill_entire_gap_not_mixed_hours(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    absent={('A',h) for h in list(hours(BASE,BASE+timedelta(hours=5)))}
    ingest(store,BASE,end,rows(BASE,end,missing=absent))
    # Fill only three of five through second source: still pending.
    ingest(store,BASE,BASE+timedelta(hours=3),rows(BASE,BASE+timedelta(hours=3),codes=('A',)),
           source='secondary',station_types=['国控'],observed=end+timedelta(minutes=31))
    assert report(store,end)['entries'][0]['backfill_status']=='待回补'
    ingest(store,BASE,end,rows(BASE,end,codes=('A',)),source='secondary',station_types=['国控'],
           observed=end+timedelta(minutes=32))
    entry=report(store,end)['entries'][0]
    assert entry['backfill_status']=='已回补' and entry['backfill_sources']==['secondary']
    # Originally observed evidence survives the fill.
    assert entry['affected_hours']==5


def test_fully_backfilled_outage_is_reported_then_leaves_window(tmp_path):
    """整站缺数被平台整段回补：事件不消失，窗口内按已恢复+已回补列出，窗口外脱落。"""
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    # Nothing arrives on the first pass, then the whole window is backfilled.
    ingest(store,BASE,end,[],observed=end+timedelta(minutes=20))
    ingest(store,BASE,end,rows(BASE,end),observed=end+timedelta(minutes=30))
    entry=[e for e in report(store,end)['entries'] if e['code']=='A'][0]
    assert entry['affected_hours']==24 and entry['recovered']
    assert entry['backfill_status']=='已回补'
    assert entry['missing_parameters']==['co','nO2','o3','pM10','pM2_5','sO2']
    # A stale re-check with an older timestamp must not resurrect the gap.
    ingest(store,BASE,end,[],observed=end+timedelta(minutes=25))
    entry=[e for e in report(store,end)['entries'] if e['code']=='A'][0]
    assert entry['recovered'] and entry['backfill_status']=='已回补'
    # Once the healed episode falls out of the 24h window it stops being listed.
    assert report(store,end+timedelta(days=1))['entries']==[]


def test_only_gaps_over_four_hours_are_recorded(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    missing={('A',h) for h in hours(BASE,BASE+timedelta(hours=4))}
    missing.update(('B',h) for h in hours(BASE,BASE+timedelta(hours=5)))
    ingest(store,BASE,end,rows(BASE,end,missing=missing))
    # A 4-hour gap now counts too (离线4小时也算); 5-hour likewise.
    entries=report(store,end)['entries']
    assert [e['code'] for e in entries]==['A','B']
    assert [e['affected_hours'] for e in entries]==[4,5]
    assert entries[0]['evidence_kind'].startswith('整站小时数据无数据达到4小时')
    assert any('连续4小时整站无数据即列入日报' in item for item in report(store,end)['limitations'])


def test_entries_list_earliest_offline_start_first(tmp_path):
    """事件按离线开始时间升序：先离线的排在前面，不按城市/编码。"""
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    # A（国控、编码靠前）离线较晚；B（省控）离线较早：B 必须排在前面。
    missing={('A',h) for h in hours(BASE+timedelta(hours=10),BASE+timedelta(hours=15))}
    ingest(store,BASE,end,rows(BASE,end,missing=missing))
    # A comes back one observation later; B goes down in the same slice.
    missing={('B',h) for h in hours(BASE+timedelta(hours=2),BASE+timedelta(hours=7))}
    ingest(store,BASE,end,rows(BASE,end,missing=missing),observed=end+timedelta(minutes=31))
    entries=report(store,end)['entries']
    assert [e['code'] for e in entries]==['B','A']
    assert local_time(entries[0]['offline_start'])<local_time(entries[1]['offline_start'])


class FakeSource:
    calls=[]
    def __init__(self,config):pass
    def fetch(self,codes,start,end):
        self.calls.append((codes,start,end))
        return rows(start,end,codes=[c for c in codes if c!='OLD'])


def config():
    return {'stations':ROSTER,'sources':[{'name':'primary'}],
            'national_sources':['primary'],'provincial_source':'primary','bootstrap_hours':48}


def test_collector_slicing_raw_preservation_and_word(tmp_path):
    now=BASE+timedelta(days=1,minutes=30)
    result=collect(config(),now=now,root=tmp_path,source_factory=FakeSource)
    assert result['success']
    assert len(list((tmp_path/'snapshots').rglob('*.json.gz')))>=2
    r=generate_report(config(),now=now,root=tmp_path,refresh=False)
    assert r['report_ready'] and r['unverified_station_count']==1
    from docx import Document
    content='\n'.join(p.text for p in Document(r['word_path']).paragraphs)
    assert '独立发布源未接入' in content
    assert '无记录候选站点' in content


def test_arrival_grace_and_future_window_rejected(tmp_path):
    with pytest.raises(ValueError):
        collect(config(),now=BASE+timedelta(minutes=10),end=BASE,root=tmp_path,source_factory=FakeSource)
    with pytest.raises(ValueError):
        generate_report(config(),now=BASE,root=tmp_path,refresh=False)


def test_single_factor_gap_never_initiates_offline_event(tmp_path):
    """单因子缺失不构成站点离线：没有整站无数据小时就不报事件。"""
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    records=rows(BASE,end)
    for record in records:
        if record['code']=='B':record['co']='—'
    ingest(store,BASE,end,records)
    assert [e for e in report(store,end)['entries'] if e['code']=='B']==[]


def test_offline_followed_by_single_factor_gap_stays_unrecovered(tmp_path):
    """整站离线后数据回来、但仍有因子无数据：事件未恢复，时长只按整站无数据小时计。"""
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    gap=BASE+timedelta(hours=4)
    # Phase 1: 4 hours of all-parameter silence gets observed.
    absent={('B',h) for h in hours(BASE,gap)}
    ingest(store,BASE,gap,rows(BASE,gap,missing=absent),observed=gap+timedelta(minutes=30))
    # Phase 2: data returns for the rest of the window, but CO never recovers.
    rest=[{'code':'B','timePoint':h,'sO2':'7','nO2':'0','pM10':'11','co':'—',
           'o3':'30','pM2_5':'8'} for h in hours(gap,end)]
    ingest(store,gap,end,rest,observed=end+timedelta(minutes=30))
    entries=[e for e in report(store,end)['entries'] if e['code']=='B']
    assert len(entries)==1
    assert not entries[0]['recovered']
    assert entries[0]['unresolved_factors']['missing']==['co']
    # The impaired tail proves the station uploads again: it must not inflate
    # the reported offline duration beyond the 4 observed outage hours.
    assert entries[0]['affected_hours']==4


def test_resumed_upload_partial_hour_not_counted(tmp_path):
    """高新知青 11-17 模式：整站无数据5小时后恢复上传，仅 PM2.5 再缺1小时。

    恢复上传的部分缺失小时不是离线小时：不延长起止、不计入时长，
    离线时间与影响数据时长只覆盖整站无数据时段。
    """
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    offline=set(hours(BASE+timedelta(hours=16),BASE+timedelta(hours=21)))
    impaired=set(hours(BASE+timedelta(hours=21),BASE+timedelta(hours=22)))
    absent={('A',h) for h in offline}
    records=rows(BASE,end,missing=absent)
    for record in records:
        if record['code']=='A' and record['timePoint'] in impaired:
            record['pM2_5']='—'
    ingest(store,BASE,end,records)
    entries=[e for e in report(store,end)['entries'] if e['code']=='A']
    assert len(entries)==1
    entry=entries[0]
    start,end_offline=local_time(BASE+timedelta(hours=16)),local_time(BASE+timedelta(hours=21))
    assert local_time(entry['offline_start'])==start
    assert local_time(entry['offline_end'])==end_offline
    assert entry['affected_hours']==5
    assert entry['window_affected_hours']==5
    assert entry['observed_missing_hours']==5
    assert entry['recovered']
    assert entry['unresolved_factors'] is None
    assert entry['offline_spans']==[{'start':start.isoformat(),'end':end_offline.isoformat()}]
    assert entry['remaining_hours']['primary']==list(hours(BASE+timedelta(hours=16),BASE+timedelta(hours=21)))


def test_partial_gap_does_not_bridge_outages_to_threshold(tmp_path):
    """部分缺失小时不参与资格：3小时整站缺失 + 5小时部分缺失 + 3小时整站缺失。

    部分缺失隔断超过3小时不合并，各段整站无数据均不足4小时，不列入。
    """
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    absent={('A',h) for h in hours(BASE+timedelta(hours=5),BASE+timedelta(hours=8))}
    absent|={('A',h) for h in hours(BASE+timedelta(hours=13),BASE+timedelta(hours=16))}
    impaired=set(hours(BASE+timedelta(hours=8),BASE+timedelta(hours=13)))
    records=rows(BASE,end,missing=absent)
    for record in records:
        if record['code']=='A' and record['timePoint'] in impaired:
            record['co']='—'
    ingest(store,BASE,end,records)
    assert [e for e in report(store,end)['entries'] if e['code']=='A']==[]


def test_malformed_response_not_persisted_as_station_outage(tmp_path):
    class Malformed(FakeSource):
        def fetch(self,codes,start,end):
            return [{'code':'A','timePoint':'not-a-time'}]
    result=collect(config(),now=BASE+timedelta(days=1,minutes=30),root=tmp_path,source_factory=Malformed)
    assert not result['success']
    store=MonitorStore(tmp_path/'monitor.sqlite3')
    assert not report(store,BASE+timedelta(days=1))['entries']


def test_http_empty_and_truncated_response_are_not_accepted():
    from app.services.station_operation_monitor.runtime import StationHourHTTPSource
    class Response:
        status_code=200
        def raise_for_status(self):pass
        def json(self):return {'success':True,'result':[]}
    class Session:
        def post(self,*args,**kwargs):return Response()
    source=StationHourHTTPSource({'base_url':'https://example.invalid','hour_endpoint':'/hours'})
    source.token='test';source.session=Session()
    with pytest.raises(RuntimeError,match='empty'):
        source.fetch(['A'],BASE,BASE+timedelta(hours=1))


def test_report_no_observations_is_incomplete(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    r=report(store,BASE+timedelta(days=1))
    assert not r['report_ready'] and not r['entries']


def test_unrecoverable_requires_attributable_confirmation(tmp_path):
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    absent={('B',h) for h in hours(BASE,BASE+timedelta(hours=5))}
    ingest(store,BASE,end,rows(BASE,end,missing=absent))
    cfg=config()
    confirmation={'code':'B','start':BASE.isoformat(),'end':(BASE+timedelta(hours=5)).isoformat(),
                  'reason':'原始记录丢失','confirmed_by':'运维核实','confirmed_at':end.isoformat()}
    cfg['unrecoverable_confirmations']=[confirmation]
    r=generate_report(cfg,now=end+timedelta(minutes=30),root=tmp_path,refresh=False)
    import json
    assert json.load(open(r['report_input_path'],encoding='utf-8'))['entries'][0]['backfill_status']=='待回补'
    confirmation['evidence']='工单TEST-001的核实记录'
    r=generate_report(cfg,now=end+timedelta(minutes=30),root=tmp_path,refresh=False)
    assert json.load(open(r['report_input_path'],encoding='utf-8'))['entries'][0]['backfill_status']=='无法回补'


def test_continuously_offline_events_remain_after_three_report_days(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    gap_end=BASE+timedelta(hours=5)
    absent={('A',h) for h in hours(BASE,gap_end)}
    # No data returns after the gap, so the incident must remain beyond day three.
    ingest(store,BASE,gap_end,rows(BASE,gap_end,codes=('A',),missing=absent),
           observed=gap_end+timedelta(minutes=30),station_types=['国控'])
    listed=[[e['code'] for e in report(store,BASE+timedelta(days=day))['entries']]
            for day in (1,2,3,4,10)]
    assert listed==[['A']]*5


def test_record_feedback_closes_tracking_and_fills_reason(tmp_path):
    from app.services.station_operation_monitor.feedback import record_feedback
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    absent={('B',h) for h in hours(BASE,BASE+timedelta(hours=5))}
    ingest(store,BASE,end,rows(BASE,end,missing=absent))
    cfg=config()
    feedback=record_feedback(cfg,station='B',reason='光缆中断',unrecoverable=True,
                             feedback_by='李四',feedback_at=end-timedelta(hours=1),root=tmp_path)
    assert feedback['record']['code']=='B' and feedback['matched_events']
    result=generate_report(cfg,now=end+timedelta(minutes=40),root=tmp_path,refresh=False)
    import json
    entries=json.load(open(result['report_input_path'],encoding='utf-8'))['entries']
    assert entries and entries[0]['issue_reason']=='光缆中断'
    assert entries[0]['backfill_status']=='无法回补'
    from docx import Document
    table_text='\n'.join(cell.text for table in Document(result['word_path']).tables
                         for row in table.rows for cell in row.cells)
    assert '光缆中断' in table_text
    # 备注列只写状态词：反馈人与关闭跟进细节留在反馈记录，不再进表格。
    assert '数据无法回补' in table_text and '李四' not in table_text
    # Feedback recorded before the report day closes tracking entirely.
    result2=generate_report(cfg,now=end+timedelta(days=1,minutes=40),root=tmp_path,refresh=False)
    assert not json.load(open(result2['report_input_path'],encoding='utf-8'))['entries']


def test_unrecoverable_feedback_stops_pending_refetch(tmp_path):
    from app.services.station_operation_monitor.feedback import record_feedback
    from app.services.station_operation_monitor.runtime import collect

    class Spy:
        calls=[]
        def __init__(self,config):pass
        def fetch(self,codes,start,end):
            self.calls.append((tuple(codes),start,end))
            return rows(start,end,codes=[c for c in codes if c!='OLD'])

    def prepare(root):
        store=MonitorStore(root/'monitor.sqlite3');store.seed(ROSTER)
        gap_start=BASE-timedelta(days=2)
        absent={('B',h) for h in hours(gap_start+timedelta(hours=2),gap_start+timedelta(hours=4))}
        # Window ends inside the outage so no later complete hour exists and the
        # gap stays pending (ongoing offline).
        ingest(store,gap_start,gap_start+timedelta(hours=3),
               rows(gap_start,gap_start+timedelta(hours=3),missing=absent),
               observed=gap_start+timedelta(hours=3,minutes=30))

    control=tmp_path/'control';control.mkdir();prepare(control)
    Spy.calls.clear()
    collect(config(),now=BASE+timedelta(days=1,minutes=30),root=control,source_factory=Spy)
    assert any(local_time(c[2])<=BASE for c in Spy.calls)
    closed=tmp_path/'closed';closed.mkdir();prepare(closed)
    gap_start=BASE-timedelta(days=2)
    record_feedback(config(),station='B',reason='设备报废',unrecoverable=True,
                    start=gap_start+timedelta(hours=2),end=gap_start+timedelta(hours=4),
                    feedback_at=BASE-timedelta(days=1),root=closed)
    Spy.calls.clear()
    collect(config(),now=BASE+timedelta(days=1,minutes=40),root=closed,source_factory=Spy)
    assert Spy.calls and all(local_time(c[2])>=BASE-timedelta(days=1) for c in Spy.calls)


def test_feedback_requires_matching_station(tmp_path):
    from app.services.station_operation_monitor.feedback import record_feedback
    with pytest.raises(ValueError,match='站点名录'):
        record_feedback(config(),station='NOPE',reason='x',unrecoverable=True,root=tmp_path)


def test_pending_rechecks_ongoing_and_recent_unbackfilled_spans(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    absent={('B',h) for h in hours(BASE,BASE+timedelta(hours=2))}
    absent.update(('B',h) for h in hours(BASE+timedelta(hours=20),end))
    ingest(store,BASE,end,rows(BASE,end,missing=absent))
    # Both gaps are recent and still missing. The first has complete data after
    # it, but until the platform backfills it the report can only say 待回补,
    # so it stays in the rotation next to the outage with no later data.
    intervals=store.pending_hours(before=BASE)
    assert [(local_time(i['start']),local_time(i['end'])) for i in intervals]==[
        (local_time(BASE+timedelta(hours=1)),local_time(BASE+timedelta(hours=2))),
        (local_time(BASE+timedelta(hours=21)),local_time(BASE+timedelta(hours=24)))]
    # Past the retention horizon the recovered gap leaves the rotation; the
    # trailing outage is re-asked whatever its age.
    intervals=store.pending_hours(before=end-timedelta(hours=3))
    assert len(intervals)==1
    assert local_time(intervals[0]['start'])==local_time(BASE+timedelta(hours=21))
    assert local_time(intervals[0]['end'])==local_time(BASE+timedelta(hours=24))


def test_late_backfill_after_lookback_is_detected(tmp_path):
    """南沙大稳 12-17 模式：缺数小时滑出回看窗、其后站点又有数据，迟到回补曾发现不了。

    仍缺失的小时留在回扫里，迟到的回补拿到后日报改标"已回补"；
    超过保留期的小时不再追问。
    """
    roster=[{'code':code,'name':code,'city':'测试市','type':'国控','confirmed':True,'active':True}
            for code in ('A','B','C','D','E')]
    cfg={'stations':roster,'sources':[{'name':'primary'}],'national_sources':['primary'],
         'provincial_source':'primary','lookback_hours':6}
    late={('B',hour_key(BASE+timedelta(hours=k))) for k in (2,3,4,5)}

    class Platform:
        calls=[]
        backfilled=False
        def __init__(self,config):pass
        def fetch(self,codes,start,end):
            self.calls.append((start,end))
            return rows(start,end,codes=codes,missing=() if self.backfilled else late)

    def prepared(name):
        root=tmp_path/name;root.mkdir()
        store=MonitorStore(root/'monitor.sqlite3');store.seed(roster)
        ingest(store,BASE,BASE+timedelta(hours=10),
               rows(BASE,BASE+timedelta(hours=10),codes=tuple('ABCDE'),missing=late))
        (root/'initialized.json').write_text('{}')
        return root,store

    # Next day's run: the four hours lie outside its 6-hour lookback window.
    now=BASE+timedelta(days=1,minutes=30)
    root,store=prepared('pending')
    Platform.calls.clear();Platform.backfilled=False
    assert collect(cfg,now=now,root=root,source_factory=Platform)['success']
    # The four hours lie outside its 6-hour lookback window: one re-check window.
    assert [(local_time(c[0]),local_time(c[1])) for c in Platform.calls]==[
        (BASE+timedelta(hours=1),BASE+timedelta(hours=5)),(BASE+timedelta(hours=18),BASE+timedelta(days=1))]
    # Still absent after the re-check: the report keeps 待回补 and the hours
    # stay queued for the next run.
    entry=[e for e in report(store,BASE+timedelta(days=1))['entries'] if e['code']=='B'][0]
    assert entry['backfill_status']=='待回补'
    assert entry['remaining_hours']['primary']==sorted(late_h[1] for late_h in late)
    assert [(local_time(i['start']),local_time(i['end'])) for i in store.pending_hours(before=now-timedelta(hours=72))
            if i['code']=='B']==[(BASE+timedelta(hours=2),BASE+timedelta(hours=5))]

    root,store=prepared('backfilled')
    Platform.calls.clear();Platform.backfilled=True
    assert collect(cfg,now=now,root=root,source_factory=Platform)['success']
    entry=[e for e in report(store,BASE+timedelta(days=1))['entries'] if e['code']=='B'][0]
    assert entry['affected_hours']==4 and entry['recovered']
    assert entry['backfill_status']=='已回补' and entry['remaining_hours']['primary']==[]

    # Past the retention horizon the upstream is no longer asked.
    root,store=prepared('expired')
    Platform.calls.clear()
    assert collect({**cfg,'unpublished_retention_hours':12},now=now,root=root,source_factory=Platform)['success']
    assert [local_time(c[0]) for c in Platform.calls]==[BASE+timedelta(hours=18)]


def test_single_parameter_gap_is_not_an_offline_incident(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    records=rows(BASE,end)
    for record in records:
        if record['timePoint'] in set(hours(BASE,BASE+timedelta(hours=5))):
            record['o3']='—'
    ingest(store,BASE,end,records)
    # A station uploading the other parameters is not offline no matter how
    # long one parameter stays empty; the gap stays in raw evidence only.
    assert report(store,end)['entries']==[]


def test_intermittent_outages_merge_into_one_cumulative_event(tmp_path):
    """窗口内被正常小时隔开的间断缺数合并为一个事件累计时长；两段各有连续5小时同时缺失，列入。"""
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    labels=list(hours(BASE,end))
    ingest(store,BASE,end,rows(BASE,end,missing={('A',h) for h in labels[0:5]}|{('A',h) for h in labels[6:11]}))
    entries=report(store,end)['entries']
    assert len(entries)==1
    entry=entries[0]
    # 10 missing hours; the single healthy break hour is not counted.
    assert entry['affected_hours']==10
    assert entry['offline_spans']==[
        {'start':BASE.isoformat(),'end':(BASE+timedelta(hours=5)).isoformat()},
        {'start':(BASE+timedelta(hours=6)).isoformat(),'end':(BASE+timedelta(hours=11)).isoformat()},
    ]
    assert entry['recovered']


def test_intermittent_outages_below_four_total_hours_not_listed(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    labels=list(hours(BASE,end))
    missing={('A',h) for h in labels[0:2]}|{('A',h) for h in labels[3:4]}
    ingest(store,BASE,end,rows(BASE,end,missing=missing))
    assert report(store,end)['entries']==[]


def test_intermittent_outages_never_down_together_are_not_listed(tmp_path):
    """3小时 + 正常1小时 + 3小时：累计6小时，但从未同时缺到4小时，不列入。"""
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    labels=list(hours(BASE,end))
    missing={('A',h) for h in labels[0:3]}|{('A',h) for h in labels[4:7]}
    ingest(store,BASE,end,rows(BASE,end,missing=missing))
    assert [e for e in report(store,end)['entries'] if e['code']=='A']==[]


def observe_like_collector(store, down, back, *, until=14, lookback=6):
    """Observe the way the hourly collector does: every hour re-reads the
    trailing `lookback` hours. Hour k (label BASE+k h) is absent until the
    observation `back[k]`, and absent throughout when `back` has no entry."""
    for t in range(min(down), until+1):
        start,end=BASE+timedelta(hours=t-lookback),BASE+timedelta(hours=t)
        missing={('B',hour_key(BASE+timedelta(hours=k))) for k in down if k<=t and t<back.get(k,until+1)}
        ingest(store,start,end,rows(start,end,missing=missing),
               observed=BASE+timedelta(hours=t,minutes=30))
    end=BASE+timedelta(days=1)
    ingest(store,BASE+timedelta(hours=until),end,rows(BASE+timedelta(hours=until),end))


def test_late_hour_beside_a_three_hour_gap_is_not_an_outage(tmp_path):
    """西马 12-16 模式：09时迟到约3小时，10-12时始终未到。

    先后缺4小时，但同一时刻最多缺3小时，不列入；迟到的那一小时再晚到一轮，
    四小时曾同时缺失，列入。
    """
    store=MonitorStore(tmp_path/'first.sqlite');store.seed(ROSTER)
    observe_like_collector(store,down={9,10,11,12},back={9:12})
    assert [e for e in report(store,BASE+timedelta(days=1))['entries'] if e['code']=='B']==[]
    store=MonitorStore(tmp_path/'second.sqlite');store.seed(ROSTER)
    observe_like_collector(store,down={9,10,11,12},back={9:13})
    entry=[e for e in report(store,BASE+timedelta(days=1))['entries'] if e['code']=='B'][0]
    assert entry['affected_hours']==4 and entry['recovered']
    assert local_time(entry['offline_start'])==local_time(BASE+timedelta(hours=8))


def test_single_missing_hours_spread_over_a_day_are_not_an_outage(tmp_path):
    """南沙大稳 12-17 模式：4个互不相邻的单小时缺报，各自下一轮即到，累计满4小时。

    从未同时缺到4小时，不列入。
    """
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    down={2,6,8,10}
    observe_like_collector(store,down=down,back={k:k+1 for k in down},until=12)
    assert [e for e in report(store,BASE+timedelta(days=1))['entries'] if e['code']=='B']==[]


def test_gap_outside_window_keeps_old_episode_separate(tmp_path):
    """正常时段延伸到窗口之前：历史已恢复缺数不与本窗口新缺数串联。"""
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    old_gap={('A',h) for h in hours(BASE-timedelta(hours=4),BASE-timedelta(hours=2))}
    new_gap={('A',h) for h in hours(BASE+timedelta(hours=2),BASE+timedelta(hours=7))}
    ingest(store,BASE-timedelta(hours=4),end,rows(BASE-timedelta(hours=4),end,missing=old_gap|new_gap))
    entries=report(store,end)['entries']
    # Only the new 5h outage is listed; the healed pre-window blip drops out.
    assert [e['affected_hours'] for e in entries]==[5]
    assert entries[0]['offline_start']==(BASE+timedelta(hours=2)).isoformat()


def test_single_parameter_gap_at_cutoff_does_not_block_recovery(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    absent={('A',h) for h in hours(BASE,BASE+timedelta(hours=5))}
    records=[r for r in rows(BASE,end) if (r['code'],r['timePoint']) not in absent]
    for record in records:
        if record['code']=='A' and record['timePoint'] in hours(end-timedelta(hours=2),end):
            record['o3']='—'
    ingest(store,BASE,end,records)
    entry=report(store,end)['entries'][0]
    # The earlier outage healed (backfilled cleanly), and the cutoff-hour single
    # factor gap never initiates an episode of its own.
    assert entry['recovered'] and entry['missing_parameters']==['co','nO2','o3','pM10','pM2_5','sO2']


@pytest.mark.asyncio
async def test_report_tool_publishes_word_and_pdf_to_session_catalog(tmp_path, monkeypatch):
    from app.services.station_operation_monitor import runtime, word
    from app.tools import create_global_tool_registry
    from app.project_config import load_project_context
    from app.agent.resources.runtime import persist_tool_result_resources
    from app.agent.resources.resource_service import SessionResourceService
    from app.scheduled_tasks.result_extraction import declared_file_paths
    doc=tmp_path/'日报.docx';doc.write_bytes(b'word')
    pdf=tmp_path/'日报.pdf';pdf.write_bytes(b'%PDF-1.4')
    monkeypatch.setattr(runtime,'generate_report',lambda **kwargs:{'success':True,'report_ready':True,'word_path':str(doc)})
    monkeypatch.setattr(word,'render_pdf_preview',lambda path:pdf)
    result=await create_global_tool_registry(load_project_context("guangdong")).get_tool("station_operation_daily").execute()
    assert len(result['resources'])==2 and 'resources' not in result['data']
    service=SessionResourceService.in_memory()
    await persist_tool_result_resources(service,'report-session','report-run',
        {'type':'tool_result','data':{'tool_name':'station_operation_daily','result':result}},turn_sequence=1)
    resources=(await service.list_resources('report-session')).resources
    assert len(resources)==2
    primary=next(r for r in resources if r.relation=='primary')
    preview=next(r for r in resources if r.relation=='preview')
    assert preview.parent_resource_id==primary.resource_id
    assert preview.renderer=='pdf' and 'preview' in preview.capabilities
    assert declared_file_paths(result)==[str(doc),str(pdf)]


def test_scheduled_result_extracts_declared_document_locators():
    from app.scheduled_tasks.models.execution import TaskExecution
    from app.scheduled_tasks.result_extraction import extract_task_result
    execution=TaskExecution(execution_id='e',task_id='t',task_name='日报',status='success',total_steps=1)
    result=extract_task_result(execution,None,{'tool_calls':[{'tool':'station_operation_daily','result':{
        'resources':[{'locator':{'path':'backend/reports/日报.docx'}},
                     {'locator':{'path':'backend/reports/日报.pdf'}}]}}]})
    assert result.document_paths==['backend/reports/日报.docx','backend/reports/日报.pdf']


def test_recovered_event_exits_once_its_recovery_leaves_the_window(tmp_path):
    """离线时段出窗后，恢复时刻仍在窗口内的事件再收口一次；恢复也出窗才脱落。"""
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    gap_end=BASE+timedelta(hours=5)
    absent={('A',h) for h in hours(BASE,gap_end)}
    ingest(store,BASE,end,rows(BASE,end,missing=absent))
    assert report(store,gap_end+timedelta(hours=23))['entries']
    # Offline hours all before the window, first complete hour inside it.
    closure=report(store,gap_end+timedelta(hours=24))['entries']
    assert len(closure)==1 and closure[0]['recovered'] and closure[0]['window_affected_hours']==0
    assert report(store,gap_end+timedelta(hours=25))['entries']==[]


def test_event_recovered_after_report_closes_in_the_next_report(tmp_path):
    """出报后恢复、离线时段已出窗的事件：下一期以已恢复列出一次，再下一期脱落。

    高明杨和 2026-12-20：离线持续到 10 时截止，11 时才传齐，前一期写持续跟进，
    下一期原先直接消失。"""
    from app.services.station_operation_monitor.word import incident_text
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    day1,day2,day3=(BASE+timedelta(days=day) for day in (1,2,3))
    absent={('A',h) for h in hours(BASE+timedelta(hours=13),day1)}
    ingest(store,BASE,day1,rows(BASE,day1,missing=absent))
    first=report(store,day1)['entries'][0]
    assert first['affected_hours']==11 and not first['recovered']
    # Complete again from 11时 on; the gap itself stays unbackfilled.
    ingest(store,day1,day2,rows(day1,day2))
    closure=report(store,day2)['entries']
    assert len(closure)==1
    assert closure[0]['recovered'] and closure[0]['backfill_status']=='待回补'
    assert closure[0]['window_affected_hours']==0 and closure[0]['affected_hours']==11
    assert incident_text(closure[0])=='测试市一站：累计影响数据时长11小时，现已恢复正常，数据待回补。'
    ingest(store,day2,day3,rows(day2,day3))
    assert report(store,day3)['entries']==[]


def test_backfilled_gap_closes_once_when_station_never_becomes_complete(tmp_path):
    """回补型恢复同样收口：事件后站点只传部分参数，缺失时段被整段补回的当期列出，再下一期脱落。"""
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    day1,day2,day3=(BASE+timedelta(days=day) for day in (1,2,3))
    absent={('A',h) for h in hours(BASE+timedelta(hours=13),day1)}
    ingest(store,BASE,day1,rows(BASE,day1,missing=absent))
    assert not report(store,day1)['entries'][0]['recovered']
    # A uploads again but o3 stays '—'; the platform refills the whole gap by the report.
    partial=rows(day1,day2)
    for record in partial:
        if record['code']=='A':record['o3']='—'
    ingest(store,day1,day2,partial)
    ingest(store,BASE,day1,rows(BASE,day1,codes=('A',)),observed=day2+timedelta(minutes=30),
           station_types=['国控'])
    entry=report(store,day2)['entries'][0]
    assert entry['recovered'] and entry['backfill_status']=='已回补' and entry['window_affected_hours']==0
    ingest(store,day2,day3,rows(day2,day3))
    assert report(store,day3)['entries']==[]


def test_new_outage_does_not_reopen_old_recovered_event(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    first_end=BASE+timedelta(days=1)
    absent={('A',h) for h in hours(BASE,BASE+timedelta(hours=5))}
    ingest(store,BASE,first_end,rows(BASE,first_end,missing=absent))
    end=first_end+timedelta(days=1)
    absent={('A',h) for h in hours(end-timedelta(hours=5),end)}
    ingest(store,first_end,end,rows(first_end,end,missing=absent))
    entries=report(store,end)['entries']
    assert len(entries)==1 and not entries[0]['recovered']
    assert local_time(entries[0]['offline_start'])==end-timedelta(hours=5)


def test_fixed_template_rejects_extra_content(tmp_path):
    import json
    from docx import Document
    from docx.shared import Pt
    from app.services.station_operation_monitor.word import write_word, validate_template_format
    source = _daily_template(tmp_path)
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1);ingest(store,BASE,end,rows(BASE,end))
    data=report(store,end);output=tmp_path/'日报.docx'
    write_word(data,{'template_path':str(source),'prepared_by':'其他编制','reviewed_by':'其他校核'},output)
    assert json.loads(output.with_suffix('.format.json').read_text(encoding='utf-8'))['checks']['fixed_content']
    document=Document(output)
    assert document.paragraphs[10].text == '编制：许凡                              校核：张涛'
    assert document.paragraphs[11].text == '主送：省生态环境厅监测处                抄送：各驻市站'
    assert not any(p.text=='数据核查说明' for p in document.paragraphs)
    assert document.paragraphs[7].text == '过去24小时内，无国控站点出现过离线达到4小时的情况。'
    assert document.paragraphs[9].text == '过去24小时内，无省控站点出现过离线达到4小时的情况。'
    document.paragraphs[7].text = '过去24小时内，无国控站点出现数据缺失的情况。'
    document.save(output)
    with pytest.raises(ValueError, match='section_wording'):
        validate_template_format(source,output,data=data)
    write_word(data,{'template_path':str(source)},output)
    document=Document(output)
    document.paragraphs[10].text = '编制：其他人员 校核：其他人员'
    document.save(output)
    with pytest.raises(ValueError,match='fixed_signatures_recipients'):
        validate_template_format(source,output,data=data)
    write_word(data,{'template_path':str(source)},output)
    document=Document(output)
    document.add_paragraph('擅自添加的总结');document.save(output)
    with pytest.raises(ValueError,match='fixed_content'):
        validate_template_format(source,output,data=data)


@pytest.mark.asyncio
async def test_fixed_workflow_rejects_unapproved_arguments():
    from types import SimpleNamespace
    from app.project_config.extensions.guangdong.backend.workflows.station_operation import run_daily_report
    task=SimpleNamespace(workflow_args={'extra_paragraph':'自由发挥'})
    with pytest.raises(ValueError):
        await run_daily_report(task,SimpleNamespace())


def _daily_template(tmp_path):
    from docx import Document
    from docx.shared import Pt
    template=Document()
    labels=['广东省空气质量国控和省控站点','运行监控日报','日期','单位','分隔线','统计说明',
            '国控站点','国控摘要','事件一','事件二','省控站点','省控摘要','编制：许凡                              校核：张涛',
            '主送：省生态环境厅监测处                抄送：各驻市站',
            '','附件：','国控站点离线记录表','','省控站点离线记录表','']
    for text in labels:
        p=template.add_paragraph();p.paragraph_format.space_before=Pt(0);p.add_run(text).font.size=Pt(16)
        for _ in range(5):p.add_run('').font.size=Pt(16)
    for kind in ('国控','省控'):
        table=template.add_table(rows=2,cols=9)
        for cell in table.rows[0].cells:cell.text='表头'
        for cell in table.rows[1].cells:
            cell.text='示例';cell.paragraphs[0].runs[0].font.size=Pt(9)
        if kind == '省控':table.rows[1].cells[3].paragraphs[0].runs[0].font.size=None
    source=tmp_path/'template.docx';template.save(source)
    return source


def test_report_text_and_table_match_business_template(tmp_path):
    from docx import Document
    from app.services.station_operation_monitor.word import write_word
    source = _daily_template(tmp_path)
    common = dict(city='揭阳', name='产业园龙尾', type='省控', recovered=False,
                  offline_start='2026-10-09T17:00:00+08:00', offline_end='2026-10-12T10:00:00+08:00',
                  affected_hours=65, carry_over=True, backfill_status='待回补',
                  backfill_sources=['内部接口名'], missing_parameters=['co', 'nO2', 'o3', 'pM10', 'pM2_5', 'sO2'],
                  feedback={'feedback_by':'核实人', 'feedback_at':'2026-10-12T09:00:00+08:00', 'reason':'区域网络基站异常'})
    unresolved = dict(common, issue_reason='区域网络基站异常', data_validity_impact='否')
    recovered = dict(common, city='东莞', name='南城元美', affected_hours=5, recovered=True,
                     offline_start='2026-10-12T02:00:00+08:00', offline_end='2026-10-12T07:00:00+08:00',
                     issue_reason='数采软件故障', backfill_status='已回补', data_validity_impact='否')
    unknown = dict(common, city='茂名', name='茂石化七小', type='国控', affected_hours=14,
                   offline_start='2026-10-11T20:00:00+08:00')
    data = dict(window_end='2026-10-12T10:00:00+08:00', station_counts={'国控':122, '省控':163},
                entries=[unknown, unresolved, recovered])
    output=tmp_path/'日报.docx'
    write_word(data, {'template_path':str(source)}, output)
    d=Document(output)
    text='\n'.join(p.text for p in d.paragraphs)
    assert '过去24小时内，有1个国控站点出现过离线达到4小时的情况，经核实，情况如下：' in text
    assert '过去24小时内，有2个省控站点出现过离线达到4小时的情况，经核实，情况如下：' in text
    assert '其余国控和省控站点运行正常。' in d.paragraphs[5].text
    assert '具体如下' not in text
    assert '揭阳市产业园龙尾站：经核实为区域网络基站异常，累计影响数据时长65小时，正在持续跟进。' in text
    assert '东莞市南城元美站：经核实为数采软件故障，累计影响数据时长5小时，现已恢复正常，数据已回补。' in text
    assert '茂名市茂石化七小站：累计影响数据时长14小时，正在持续跟进。' in text
    assert [c.text for c in d.tables[1].rows[1].cells] == [
        '1','揭阳','产业园龙尾','10月9日17时-12日10时','否','65','否','区域网络基站异常','持续跟进']
    assert [c.text for c in d.tables[1].rows[2].cells] == [
        '2','东莞','南城元美','10月12日2时-7时','是','5','否','数采软件故障','数据已回补']
    assert [c.text for c in d.tables[0].rows[1].cells][-3:] == ['/','/','持续跟进']
    assert d.tables[1].rows[1].cells[3].paragraphs[0].runs[0].font.size.pt == 9
    all_text=text+'\n'+'\n'.join(c.text for table in d.tables for row in table.rows for c in row.cells)
    for forbidden in ('缺失项目', 'CO', '内部接口名', '历史未结跟进', '核实人', '关闭跟进', '原因待核实'):
        assert forbidden not in all_text


@pytest.mark.parametrize('recovered,status,note', [
    (True, '待回补', '数据待回补'), (True, '已回补', '数据已回补'),
    (False, '无法回补', '数据无法回补'), (False, '待回补', '持续跟进')])
def test_business_backfill_notes_keep_recovery_separate(recovered, status, note):
    from app.services.station_operation_monitor.word import incident_text, incident_table_values
    entry=dict(city='测试', name='测试', recovered=recovered, backfill_status=status,
               affected_hours=6, offline_start=BASE.isoformat(), offline_end=(BASE+timedelta(hours=6)).isoformat())
    values=incident_table_values(entry, 1)
    assert values[4] == ('是' if recovered else '否')
    assert values[-1] == note
    if recovered or status == '无法回补':
        assert note in incident_text(entry)


@pytest.mark.parametrize('kinds,expected', [
    (['省控'], '有1个省控站点出现过离线达到4小时的情况，其余国控和省控站点运行正常。'),
    (['国控'], '有1个国控站点出现过离线达到4小时的情况，其余国控和省控站点运行正常。'),
    (['国控','省控'], '有1个国控站点和1个省控站点出现过离线达到4小时的情况，其余国控和省控站点运行正常。'),
    ([], '无站点出现过离线达到4小时的情况，全部国控点和省控站点运行正常。')])
def test_overview_uses_exact_template_wording(kinds, expected):
    from app.services.station_operation_monitor.word import overview_summary
    entries=[dict(type=kind, city='测试', name=kind) for kind in kinds]
    # Repeated incidents at one station must not inflate the station count.
    data=dict(window_end='2026-10-19T10:00:00+08:00', report_ready=True, entries=entries+entries)
    prefix='通过广东省空气质量监测管理与发布系统检查、核对，截至10月19日10时，在过去24小时内，'
    assert overview_summary(data) == prefix + expected
    data['report_ready']=False
    assert '运行正常' not in overview_summary(data)


def test_page_numbering_survives_first_page_note(tmp_path):
    from docx import Document
    from docx.oxml import OxmlElement
    from app.services.station_operation_monitor.word import FIRST_PAGE_NOTE, write_word
    source=_daily_template(tmp_path)
    template=Document(source)
    page_field=OxmlElement('w:fldSimple')
    page_field.set('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}instr','PAGE')
    template.sections[0].footer.paragraphs[0]._p.append(page_field)
    template.save(source)
    data=dict(window_end='2026-10-20T10:00:00+08:00', station_counts={'国控':122,'省控':163}, entries=[])
    output=tmp_path/'fixed_note.docx'
    write_word(data,{'template_path':str(source)},output)
    document=Document(output)
    section=document.sections[0]
    assert section.different_first_page_header_footer
    # First-page footer mirrors the numbered footer; the note is not duplicated there.
    assert 'PAGE' in section.first_page_footer._element.xml
    assert 'PAGE' in section.footer._element.xml
    footers=[p.text for s in document.sections
             for p in list(s.footer.paragraphs)+list(s.first_page_footer.paragraphs)]
    assert all(FIRST_PAGE_NOTE not in text for text in footers)


def test_issue_label_increments_one_per_day():
    from app.services.station_operation_monitor.word import issue_label
    from app.services.station_operation_monitor.core import local_time
    cfg={'issue_anchor_date':'2026-11-09','issue_anchor_number':313,'issue_anchor_total':1076}
    assert issue_label(cfg, local_time('2026-11-09T10:00:00'))=='2026年第313期，总第1076期'
    assert issue_label(cfg, local_time('2026-11-10T10:00:00'))=='2026年第314期，总第1077期'
    assert issue_label(cfg, local_time('2026-12-01T10:00:00'))=='2026年第335期，总第1098期'
    assert issue_label({}, local_time('2026-11-09T10:00:00'))=='2026年期号待确认'


def test_issue_serial_keeps_running_across_year_boundary():
    from app.services.station_operation_monitor.word import issue_label
    from app.services.station_operation_monitor.core import local_time
    cfg={'issue_anchor_date':'2026-12-30','issue_anchor_number':364,'issue_anchor_total':1127}
    assert issue_label(cfg, local_time('2027-01-01T10:00:00'))=='2027年第366期，总第1129期'


@pytest.mark.asyncio
async def test_hourly_collect_workflow_skips_report_hour(monkeypatch):
    from types import SimpleNamespace
    from app.services.station_operation_monitor import runtime
    from app.project_config.extensions.guangdong.backend.workflows import station_operation as workflow
    calls=[]
    monkeypatch.setattr(runtime,'load_config',lambda:{'cfg':'test'})
    def fake_collect(config,now=None,**kwargs):
        calls.append(now)
        return {'success':True,'successful_slices':21,'failed_slices':[],'end':now.isoformat(),'snapshot_path':'snap'}
    monkeypatch.setattr(runtime,'collect',fake_collect)
    task=SimpleNamespace(workflow_args={})
    skipped=await workflow.run_hourly_collect(task,SimpleNamespace(),now='2026-11-05T10:30:00')
    assert '跳过' in skipped['summary'] and not calls
    result=await workflow.run_hourly_collect(task,SimpleNamespace(),now='2026-11-05T11:30:00')
    assert len(calls)==1 and '小时采集完成' in result['summary']


@pytest.mark.asyncio
async def test_hourly_collect_workflow_fails_loudly_on_failed_slices(monkeypatch):
    from types import SimpleNamespace
    from app.services.station_operation_monitor import runtime
    from app.project_config.extensions.guangdong.backend.workflows import station_operation as workflow
    monkeypatch.setattr(runtime,'load_config',lambda:{})
    monkeypatch.setattr(runtime,'collect',lambda config,now=None,**kwargs:{
        'success':False,'successful_slices':10,'failed_slices':[{'city':'广州'},{'city':'珠海'}],
        'end':'x','snapshot_path':'y'})
    with pytest.raises(ValueError,match='广州、珠海'):
        await workflow.run_hourly_collect(SimpleNamespace(workflow_args={}),SimpleNamespace(),now='2026-11-05T09:30:00')


def test_blind_window_merges_one_outage_into_cumulative_event(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    # Day-1 gap and a later gap with no observation in between: one outage.
    absent={('A',h) for h in hours(BASE,BASE+timedelta(hours=6))}
    ingest(store,BASE,BASE+timedelta(hours=6),rows(BASE,BASE+timedelta(hours=6),missing=absent))
    later=BASE+timedelta(days=1)
    absent={('A',h) for h in hours(later,later+timedelta(hours=6))}
    ingest(store,later,later+timedelta(hours=6),rows(later,later+timedelta(hours=6),missing=absent))
    end=later+timedelta(hours=6)
    entries=report(store,end)['entries']
    # Duration follows the reported span (6 observed + 18 blind + 6 observed).
    assert len(entries)==1 and entries[0]['affected_hours']==30
    assert entries[0]['observed_missing_hours']==12
    assert local_time(entries[0]['offline_start'])==BASE
    assert local_time(entries[0]['offline_end'])==end and entries[0]['carry_over']


def test_blind_window_keeps_blip_and_outage_as_one_episode(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    # A 3-hour blip, a long unobserved blind window, then a 5-hour outage: the
    # blind window cannot prove recovery, so all of it stays one episode.
    absent={('A',h) for h in hours(BASE,BASE+timedelta(hours=3))}
    ingest(store,BASE,BASE+timedelta(hours=3),rows(BASE,BASE+timedelta(hours=3),missing=absent))
    later=BASE+timedelta(days=1)
    absent={('A',h) for h in hours(later,later+timedelta(hours=5))}
    ingest(store,later,later+timedelta(hours=5),rows(later,later+timedelta(hours=5),missing=absent))
    end=later+timedelta(hours=5)
    entries=report(store,end)['entries']
    assert len(entries)==1 and entries[0]['affected_hours']==29
    assert local_time(entries[0]['offline_start'])==BASE


def test_seed_drops_stations_removed_from_roster(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite')
    store.seed(ROSTER)
    removed=store.seed([s for s in ROSTER if s['code']!='OLD'])
    assert removed==['OLD']
    assert {s['code'] for s in store.stations()}=={'A','B'}


def test_counts_report_configured_scope_not_observed_subset(tmp_path):
    store=MonitorStore(tmp_path/'state.sqlite')
    # B never returns data, so it stays inactive but must still count in scope.
    store.seed(ROSTER)
    end=BASE+timedelta(hours=1)
    ingest(store,BASE,end,rows(BASE,end,codes=('A',)))
    data=store.report(end,national_sources=['primary'],provincial_source='primary')
    assert data['station_counts']=={'国控':2,'省控':1}


def _flaky_server(fail_first=1, fail_status=500):
    """Serve `fail_first` error responses, then succeed; returns (server, state)."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    state = {'calls': 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state['calls'] += 1
            if state['calls'] <= fail_first:
                self.send_response(fail_status)
                self.end_headers()
                self.wfile.write(b'Internal Server Error')
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"success":true,"result":"token-value"}')

        def do_POST(self):
            state['calls'] += 1
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"success":true,"result":[]}')

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


def test_transient_5xx_is_retried_and_recovers():
    from app.services.station_operation_monitor.runtime import retrying_session
    server, state = _flaky_server(fail_first=1)
    try:
        session = retrying_session(attempts=3, backoff_seconds=0.01)
        response = session.get(f'http://127.0.0.1:{server.server_address[1]}/token', timeout=5)
        assert response.status_code == 200
        assert response.json()['result'] == 'token-value'
        assert state['calls'] == 2
    finally:
        server.shutdown()


def test_persistent_5xx_still_reports_real_status():
    from app.services.station_operation_monitor.runtime import retrying_session
    server, state = _flaky_server(fail_first=99)
    try:
        session = retrying_session(attempts=2, backoff_seconds=0.01)
        response = session.get(f'http://127.0.0.1:{server.server_address[1]}/token', timeout=5)
        # Retries are bounded and the surfaced status stays the upstream one.
        assert response.status_code == 500
        assert 1 < state['calls'] <= 3
    finally:
        server.shutdown()


def test_failed_slice_is_retried_once_within_same_run(tmp_path):
    """A slice that fails on first attempt but succeeds on replay is recovered."""
    class FlakyOnce:
        # Class-level: the retry pass builds a fresh source with a new session.
        calls = 0

        def __init__(self, config):
            pass

        def fetch(self, codes, start, end):
            type(self).calls += 1
            if type(self).calls == 1:
                raise RuntimeError('transient upstream 500')
            return rows(start, end, codes=[c for c in codes if c != 'OLD'])

    now = BASE + timedelta(days=1, minutes=30)
    result = collect(config(), now=now, root=tmp_path, source_factory=FlakyOnce)
    assert result['success'], result['failed_slices']
    assert result['failed_slices'] == []
    assert result['successful_slices'] >= 1


def test_muted_station_events_are_suppressed(tmp_path):
    from app.services.station_operation_monitor.runtime import _drop_muted_entries
    entries=[{'code':'1422A','offline_start':BASE.isoformat(),
              'offline_end':(BASE+timedelta(hours=6)).isoformat()},
             {'code':'B','offline_start':BASE.isoformat(),
              'offline_end':(BASE+timedelta(hours=6)).isoformat()}]
    muted=[{'code':'1422A','reason':'停机维护','start':BASE.isoformat()}]
    kept=_drop_muted_entries(entries, muted, BASE+timedelta(days=1))
    assert [e['code'] for e in kept]==['B']


def test_mute_window_does_not_hide_later_unrelated_outage(tmp_path):
    from app.services.station_operation_monitor.runtime import _drop_muted_entries
    later_start=BASE+timedelta(days=3)
    entries=[{'code':'1422A','offline_start':later_start.isoformat(),
              'offline_end':(later_start+timedelta(hours=6)).isoformat()}]
    muted=[{'code':'1422A','reason':'停机维护',
            'start':BASE.isoformat(),'end':(BASE+timedelta(days=1)).isoformat()}]
    kept=_drop_muted_entries(entries, muted, later_start+timedelta(days=1))
    assert len(kept)==1


def test_handover_note_is_native_footnote_not_page_footer():
    """The note lives in footnotes.xml so Word draws the rule above it itself."""
    from pathlib import Path
    from docx import Document
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import parse_xml
    from app.services.station_operation_monitor.word import FIRST_PAGE_NOTE, _footnote_texts
    template = Path('backend_data_registry_guangdong/station_operation_monitor/template.docx')
    if not template.is_file():
        pytest.skip('production template not present in this environment')
    document = Document(str(template))
    assert _footnote_texts(document) == [FIRST_PAGE_NOTE]
    rel = next(r for r in document.part.rels.values() if r.reltype == RT.FOOTNOTES)
    root = parse_xml(rel.target_part.blob)
    w = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    # Word's own separator footnote supplies the horizontal rule above the note.
    assert any(f.get(f'{w}type') == 'separator' for f in root.findall(f'{w}footnote'))
    # The note must not also be injected into the page footer.
    footers = [p.text for s in document.sections
               for p in list(s.footer.paragraphs) + list(s.first_page_footer.paragraphs)]
    assert all(FIRST_PAGE_NOTE not in text for text in footers)


def test_provincial_heading_keeps_footnote_anchor():
    """Rewriting the heading must not drop Word's footnote reference run."""
    from pathlib import Path
    from docx import Document
    from app.services.station_operation_monitor.word import replace_text_keeping_footnote
    template = Path('backend_data_registry_guangdong/station_operation_monitor/template.docx')
    if not template.is_file():
        pytest.skip('production template not present in this environment')
    document = Document(str(template))
    heading = next(p for p in document.paragraphs if p.text.startswith('省控站点（'))
    replace_text_keeping_footnote(heading, '省控站点（163个）：')
    assert 'footnoteReference' in heading._p.xml
    assert heading.text == '省控站点（163个）：'
    # The reference stays right after the number, before the closing bracket.
    assert heading._p.xml.index('footnoteReference') < heading._p.xml.index('）：')


def test_offline_then_single_factor_gap_is_not_listed(tmp_path):
    """德庆香山 11-09/10 模式：整站缺失后，单因子持续 '—' 未恢复。

    口径变更（2026-11-17，高新知青反馈）：恢复上传后的部分缺失小时
    不再延续事件、也不帮助凑满4小时——整站缺失仅22、23时共2小时，
    不足4小时即不列入日报（此前按延续计时会计入并持续跟进）。
    带质控标记（H/Re）的数据算已有数据，只有因子真无数据才缺数。
    """
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)

    def record(hour, pm25, extra_marks=False):
        r={'code':'A','timePoint':hour,'sO2':'7','nO2':'5','pM10':'13',
           'co':'1.0','o3':'72','pM2_5':pm25}
        if extra_marks:
            r.update({'sO2':'22(H)','nO2':'-5(H)','pM10':'24(H)','co':'1.7(H)','o3':'53(H)'})
        return r

    def at(day, hour):
        return local_time(f'2026-10-06T{hour:02d}:00:00').replace(day=day).isoformat()

    # 11-09 1-21时正常；22、23时整站缺失
    good=[record(at(9,h),'9') for h in range(1,22)]
    ingest(store,local_time('2026-10-09T20:00'),local_time('2026-10-09T22:00'),good,
           observed=local_time('2026-10-09T22:30'))
    # 11-10 00时数据回来但带 H 标记，PM2.5 '—'；01-12时仅 PM2.5 '—'
    back=[record(at(10,0),'—',extra_marks=True)]
    back+=[record(at(10,h),'—') for h in range(1,17)]
    ingest(store,local_time('2026-10-09T21:00'),local_time('2026-10-10T17:00'),back,
           observed=local_time('2026-10-10T17:30'))
    entries=[e for e in report(store,local_time('2026-10-10T17:00'))['entries']
             if e['code']=='A']
    assert entries==[]


def test_flagged_backfill_is_reported_recovered(tmp_path):
    """质控/回补标记（Re、H）是有效数据：回补后窗口内仍列为已恢复+已回补。"""
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    gap=BASE+timedelta(hours=4)
    absent={('A',h) for h in hours(BASE,gap)}
    ingest(store,BASE,gap,rows(BASE,gap,missing=absent),observed=gap+timedelta(minutes=30))
    # The platform refills the gap with 'Re'-flagged values (valid data).
    refill=[{'code':'A','timePoint':h,'sO2':'9','nO2':'6','pM10':'24',
             'co':'1.0','o3':'67','pM2_5':'10(Re)'} for h in hours(BASE,gap)]
    ingest(store,BASE,gap,refill,observed=end+timedelta(minutes=30))
    # The healed episode still forms and is listed as recovered + backfilled.
    entry=[e for e in report(store,end)['entries'] if e['code']=='A'][0]
    assert entry['affected_hours']==4 and entry['recovered']
    assert entry['backfill_status']=='已回补'
    assert entry['missing_parameters']==['co','nO2','o3','pM10','pM2_5','sO2']


def test_only_fault_flags_hide_station_data():
    """六参数全是故障标记值才算无数据；单因子带标记、H/Re、PM 仍算上传。"""
    import json
    from app.services.station_operation_monitor.core import _missing_fields
    base=rows(BASE,BASE+timedelta(hours=1),codes=('A',))[0]
    fault=dict(base,sO2='0(PS)',nO2='0(PS)',pM10='0(PS)',co='0.0(PS)',o3='20(PZ)',pM2_5='0(PS)')
    assert not normalize(fault)['present'] and not normalize(fault)['data_complete']
    assert _missing_fields(json.dumps(fault))==set(POLLUTANTS)
    # One unflagged factor is still an upload.
    assert normalize(dict(fault,co='0.8'))['data_complete']
    paired=dict(base,sO2='7(TSL)',nO2='0(TSL)',pM10='11(PM)',co='0.4(TSL)',o3='30(TSL)',pM2_5='8(PM)')
    assert normalize(paired)['present'] and normalize(paired)['data_complete']


def test_fault_flagged_hours_inside_outage_do_not_split_it(tmp_path):
    """清城银盏 12-14/12-18 模式：离线中间三小时上传全零/负值，全部带 PS/PZ 故障标记。

    这些小时不是站点恢复上传：前后两段是同一事件，按 94 小时列出；前一段
    不再因为"其后出现过数值"被当成已恢复而丢掉。
    """
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(hours=94)
    flagged=list(hours(BASE+timedelta(hours=28),BASE+timedelta(hours=30)))
    records=rows(BASE,end,missing={('B',h) for h in hours(BASE,end)})
    for hour,values in zip(flagged,[('0(PS)','0(PS)','0(PS)','0.0(PS)','20(PZ)','0(PS)'),
                                    ('13(PS)','-1(PS)','-8(PS)','2.3(PS)','20(PZ)','-2(PS)'),
                                    ('7(PS)','-2(PS)','466(PS)','2.8(PS)','19(PZ)','-92(PS)')]):
        records.append({'code':'B','timePoint':hour,**dict(zip(POLLUTANTS,values))})
    ingest(store,BASE,end,records)
    entries=[e for e in report(store,end)['entries'] if e['code']=='B']
    assert len(entries)==1
    entry=entries[0]
    assert local_time(entry['offline_start'])==local_time(BASE)
    assert local_time(entry['offline_end'])==local_time(end)
    assert entry['affected_hours']==94 and entry['observed_missing_hours']==94
    assert entry['missing_parameters']==['co','nO2','o3','pM10','pM2_5','sO2']


def test_stored_fault_flagged_uploads_are_rejudged_once(tmp_path):
    """规则生效前入库的"全故障标记上传"按存量原始记录重判一次，之后不再重复。"""
    import app.services.station_operation_monitor.core as core
    path=tmp_path/'state.sqlite'
    store=MonitorStore(path);store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    flagged=list(hours(BASE+timedelta(hours=2),BASE+timedelta(hours=5)))
    hour=next(hours(BASE,BASE+timedelta(hours=1)))
    records=rows(BASE,end,missing={('B',h) for h in hours(BASE+timedelta(hours=2),end)}|{('A',hour)})
    records.append({'code':'A','timePoint':hour,'sO2':'7(H)','nO2':'0(H)','pM10':'11(H)',
                    'co':'0.4(H)','o3':'30(H)','pM2_5':'8(H)'})
    for h in flagged:
        records.append({'code':'B','timePoint':h,'sO2':'0(PS)','nO2':'0(PS)','pM10':'0(PS)',
                        'co':'0.0(PS)','o3':'20(PZ)','pM2_5':'0(PS)'})
    # The rule before INVALID_MARKS: any numeric value was an upload.
    saved=core.INVALID_MARKS
    try:
        core.INVALID_MARKS=frozenset()
        ingest(store,BASE,end,records)
    finally:
        core.INVALID_MARKS=saved
    with store.connect() as db:
        db.execute('PRAGMA user_version=0')

    def snapshot():
        store=MonitorStore(path)
        with store.connect() as db:
            rows=[dict(r) for r in db.execute('SELECT present,data_complete,first_missing_at,first_present_at FROM cells '
                    'WHERE code=? AND hour>=? AND hour<=? ORDER BY hour',
                    ('B',flagged[0],flagged[-1]))]
            healthy=dict(db.execute('SELECT present,first_missing_at FROM cells WHERE code=? AND hour=?',
                                    ('A',hour)).fetchone())
        return rows,healthy

    rejudged,healthy=snapshot()
    # Dated from when each record first arrived, like any other first-seen missing hour.
    assert [(r['present'],r['data_complete']) for r in rejudged]==[(0,0)]*3
    assert all(r['first_missing_at']==r['first_present_at'] for r in rejudged)
    assert healthy=={'present':1,'first_missing_at':None}
    assert snapshot()==(rejudged,healthy)


def test_hour_by_hour_outage_backfilled_before_report_is_listed(tmp_path):
    """金山/龙仙模式：整站缺数被逐小时观察到、出报前已被平台回补，仍列入日报。"""
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    gap=list(hours(BASE+timedelta(hours=16),BASE+timedelta(hours=20)))
    # Each collection pass sees the outage grow hour by hour; the platform then
    # backfills the whole gap before the report cutoff. The sticky first-missing
    # evidence must keep the 4h episode reportable.
    for depth,label in enumerate(gap,start=1):
        cut=local_time(label)
        missing={('A',h) for h in gap[:depth]}
        ingest(store,BASE,cut,rows(BASE,cut,missing=missing),
               observed=cut+timedelta(minutes=30))
    ingest(store,BASE,end,rows(BASE,end),observed=end+timedelta(minutes=30))
    entry=[e for e in report(store,end)['entries'] if e['code']=='A'][0]
    assert entry['affected_hours']==4
    assert entry['offline_spans']==[{'start':(BASE+timedelta(hours=16)).isoformat(),
                                     'end':(BASE+timedelta(hours=20)).isoformat()}]
    assert entry['recovered'] and entry['backfill_status']=='已回补'
    assert entry['evidence_kind'].startswith('整站小时数据无数据达到4小时')
    assert entry['missing_parameters']==['co','nO2','o3','pM10','pM2_5','sO2']


def test_record_feedback_matches_backfilled_gap(tmp_path):
    """已回补的缺数区间仍能匹配反馈：事后核实的离线原因可以挂到事件上。"""
    from app.services.station_operation_monitor.feedback import record_feedback
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    absent={('A',h) for h in hours(BASE,BASE+timedelta(hours=6))}
    ingest(store,BASE,BASE+timedelta(hours=6),
           rows(BASE,BASE+timedelta(hours=6),missing=absent))
    ingest(store,BASE,end,rows(BASE,end))
    result=record_feedback(config(),station='A',reason='网络故障',unrecoverable=False,
                           start=BASE,end=BASE+timedelta(hours=6),root=tmp_path)
    assert result['matched_events']


def test_four_hour_offline_with_clean_backfill_is_reported_recovered(tmp_path):
    """陆河河田模式：整站缺失4小时后数据干净回补，报4小时已恢复。"""
    store=MonitorStore(tmp_path/'state.sqlite');store.seed(ROSTER)
    end=BASE+timedelta(days=1)
    absent={('A',h) for h in hours(BASE,BASE+timedelta(hours=4))}
    ingest(store,BASE,end,rows(BASE,end,missing=absent))
    entries=report(store,end)['entries']
    assert len(entries)==1 and entries[0]['affected_hours']==4
    assert entries[0]['recovered']


def test_table_remark_is_only_the_short_followup_term():
    """附表备注列只写单一状态词：不再附整站无数据时段或缺数因子说明（留存在 report_input.json）。"""
    from app.services.station_operation_monitor.word import incident_table_values
    entry=dict(city='肇庆', name='高新知青', offline_start='2026-11-17T02:00:00+08:00',
               offline_end='2026-11-17T07:00:00+08:00', affected_hours=5, recovered=True,
               backfill_status='待回补',
               offline_spans=[{'start':'2026-11-17T02:00:00+08:00','end':'2026-11-17T07:00:00+08:00'}],
               unresolved_factors={'missing':['pM2_5']})
    values=incident_table_values(entry, 1)
    assert values[-1]=='数据待回补'
    assert '整站无数据' not in values[-1] and 'PM2.5' not in values[-1]
    unrecovered=dict(entry, recovered=False)
    assert incident_table_values(unrecovered, 2)[-1]=='持续跟进'


def test_provincial_incident_numbering_restarts_from_one(tmp_path):
    """“二、省控站点”条目编号从1开始，不续“一、国控站点”章节的编号。"""
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from app.services.station_operation_monitor.word import write_word
    source=_daily_template(tmp_path)
    template=Document(source)
    numPr=OxmlElement('w:numPr')
    numId=OxmlElement('w:numId');numId.set(qn('w:val'),'2')
    numPr.append(numId)
    template.paragraphs[8]._p.get_or_add_pPr().append(numPr)
    template.save(source)
    common=dict(city='测试', recovered=True, backfill_status='已回补', affected_hours=5,
                offline_start=BASE.isoformat(), offline_end=(BASE+timedelta(hours=5)).isoformat())
    entry=dict(common, name='国站甲', type='国控')
    provincial=[dict(common, name='省站甲', type='省控'), dict(common, name='省站乙', type='省控')]
    data=dict(window_end=BASE.isoformat(), station_counts={'国控':122,'省控':163},
              entries=[entry]+provincial)
    output=tmp_path/'日报.docx'
    write_word(data, {'template_path':str(source)}, output)
    path=qn('w:pPr')+'/'+qn('w:numPr')+'/'+qn('w:numId')
    document=Document(output)
    num_of={}
    for p in document.paragraphs:
        for name in ('国站甲','省站甲','省站乙'):
            if name in p.text:
                num_of[name]=p._p.find(path).get(qn('w:val'))
    # 国控条目保持模板原编号实例；省控条目换用独立实例，编号从1重新计数。
    assert num_of['国站甲']=='2'
    restarted=num_of['省站甲']
    assert restarted==num_of['省站乙'] and restarted!='2'
    numbering=document.part.numbering_part.element
    by_id={n.get(qn('w:numId')): n for n in numbering.findall(qn('w:num'))}
    abstract=lambda nid: by_id[nid].find(qn('w:abstractNumId')).get(qn('w:val'))
    assert abstract(restarted)==abstract('2')
    override=by_id[restarted].find(qn('w:lvlOverride'))
    assert override.get(qn('w:ilvl'))=='0'
    assert override.find(qn('w:startOverride')).get(qn('w:val'))=='1'


# --- 2026-12-11 假离线事故防护：切片完整性(A) + 迟到发布(B) ---------------

# 真实一城 14~32 站在运；这是回归的形态前提（截断响应只会少给站点，不会少给整点）。
WIDE_ROSTER = [{'code': f'W{i}', 'name': f'宽站{i}', 'city': '宽市', 'type': '省控',
                'confirmed': True, 'active': True} for i in range(8)]


def wide_config():
    return {'stations': WIDE_ROSTER, 'sources': [{'name': 'primary'}],
            'national_sources': ['primary'], 'provincial_source': 'primary',
            'bootstrap_hours': 6}


class PartialSource:
    """Returns a real but truncated slice: only some of the city's stations."""
    def __init__(self, config, keep=1):
        self.keep = keep
    def fetch(self, codes, start, end):
        return rows(start, end, codes=list(codes)[:self.keep])


def test_partial_slice_is_rejected_instead_of_read_as_offline(tmp_path):
    """2026-12-10 15:30 真实形态：整点齐全但只回 1~4 个站，被当成其余站点离线。"""
    now = BASE + timedelta(hours=7)
    # 部署机有历史基线（city_baseline）：本周该城正常响应是 8 站。截断响应低于
    # 覆盖率下限即判取数失败，一个缺失 cell 都不写。
    MonitorStore(tmp_path / 'monitor.sqlite3').record_baseline('primary', '宽市', 8, now)
    result = collect(wide_config(), now=now, root=tmp_path,
                     source_factory=lambda cfg: PartialSource(cfg, keep=1))
    assert not result['success']
    assert result['failed_slices'], 'partial responses must fail the slice'
    assert all('IncompleteSlice' in item['detail'] for item in result['failed_slices'])
    store = MonitorStore(tmp_path / 'monitor.sqlite3')
    # 没有任何整点被写成「站×小时缺失」，因此不会凭空生成离线事件。
    with store.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM cells WHERE present=0').fetchone()[0] == 0


def test_first_run_without_baseline_does_not_reject_a_healthy_city(tmp_path):
    """全新库没有历史基线时只按「同响应内是否均匀」判，不拿名录数硬卡。"""
    now = BASE + timedelta(hours=7)
    result = collect(wide_config(), now=now, root=tmp_path,
                     source_factory=lambda cfg: PartialSource(cfg, keep=8))
    assert result['success'], result['failed_slices']
    store = MonitorStore(tmp_path / 'monitor.sqlite3')
    # 一次完整响应之后基线才建立，后续截断响应才能被识别。
    assert store.expected_stations('primary', '宽市', now=now) == 8


def test_baseline_ignores_truncated_responses(tmp_path):
    """截断响应不得写进基线，否则门槛被抬高后反而会拒掉健康城市。"""
    store = MonitorStore(tmp_path / 'monitor.sqlite3')
    store.seed(WIDE_ROSTER)
    store.record_baseline('primary', '宽市', 8, BASE)
    result = collect(wide_config(), now=BASE + timedelta(hours=7), root=tmp_path,
                     source_factory=lambda cfg: PartialSource(cfg, keep=1))
    assert not result['success']
    assert store.expected_stations('primary', '宽市', now=BASE + timedelta(hours=7)) == 8


def test_incomplete_slice_helper_flags_truncated_payload():
    from app.services.station_operation_monitor.runtime import (
        MIN_HOUR_COVERAGE, hour_coverage, published_through, split_published)
    start, end = BASE, BASE + timedelta(hours=6)
    codes = {s['code'] for s in WIDE_ROSTER}
    full = rows(start, end, codes=sorted(codes))
    counts = hour_coverage(full, codes, start, published_through(full))
    # hour-ending 标签：窗口 (start, end] 共 6 个整点，每点 8 站。
    assert set(counts.values()) == {8} and len(counts) == 6
    assert split_published(counts, 8) == (set(counts), set())
    # 2026-12-10 15:30 形态：整点齐全但每点只回 1 个站 → 全部扣留待重查。
    thin = rows(start, end, codes=sorted(codes)[:1])
    counts = hour_coverage(thin, codes, start, published_through(thin))
    served, withheld = split_published(counts, 8)
    assert served == set() and withheld == set(counts)
    # 2026-12-09 夜间形态：每点只回 2/9 站（0.22）→ 同样扣留，不是站点离线。
    partial = rows(start, end, codes=sorted(codes)[:2])
    counts = hour_coverage(partial, codes, start, published_through(partial))
    served, withheld = split_published(counts, 9)
    assert served == set() and withheld == set(counts)
    assert 2 / 9 < MIN_HOUR_COVERAGE


def test_unpublished_tail_hours_do_not_become_offline(tmp_path):
    """2026-12-09 夜间形态：接口只发布到 end-1，尾小时不能判为站点静默。"""
    store = MonitorStore(tmp_path / 'monitor.sqlite3')
    store.seed(WIDE_ROSTER)
    end = BASE + timedelta(hours=6)
    observed = end + timedelta(minutes=30)
    # 只有前 5 个整点已发布，第 6 个整点接口尚未产出。
    published = BASE + timedelta(hours=5)
    codes = sorted(s['code'] for s in WIDE_ROSTER)
    store.ingest(source='primary', city='宽市', start=BASE, end=end,
                 records=rows(BASE, published, codes=codes), observed_at=observed,
                 published_through=published)
    with store.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM cells WHERE hour=?',
                          (hour_key_safe(end),)).fetchone()[0] == 0, \
            '未发布的小时不写 cell，避免被读成缺失'
        assert db.execute('SELECT COUNT(*) FROM unpublished').fetchone()[0] == 1
    # 下一轮接口补齐后，这些小时正常入库，且不会被记成缺失。
    store.ingest(source='primary', city='宽市', start=BASE, end=end,
                 records=rows(BASE, end, codes=codes),
                 observed_at=observed + timedelta(hours=1), published_through=end)
    with store.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM unpublished').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM cells WHERE present=0').fetchone()[0] == 0
    assert store.unpublished_hours() == []


def test_unpublished_hours_are_requeried_by_next_collect(tmp_path):
    store = MonitorStore(tmp_path / 'monitor.sqlite3')
    store.seed(WIDE_ROSTER)
    end = BASE + timedelta(hours=6)
    codes = sorted(s['code'] for s in WIDE_ROSTER)
    store.ingest(source='primary', city='宽市', start=BASE, end=end,
                 records=rows(BASE, BASE + timedelta(hours=3), codes=codes),
                 observed_at=end + timedelta(minutes=30),
                 published_through=BASE + timedelta(hours=3))
    assert store.unpublished_hours() == [{'city': '宽市', 'source': 'primary',
                                          'start': hour_key_safe(BASE + timedelta(hours=4)),
                                          'end': hour_key_safe(BASE + timedelta(hours=6))}]


def hour_key_safe(value):
    from app.services.station_operation_monitor.core import hour_key
    return hour_key(value)


def test_baseline_is_backfilled_from_stored_cells(tmp_path):
    """全新库上线当轮：先有 cells 历史、没有基线，collect 必须自建基线再判。"""
    store = MonitorStore(tmp_path / 'monitor.sqlite3')
    store.seed(WIDE_ROSTER)
    codes = sorted(s['code'] for s in WIDE_ROSTER)
    # 先灌一批健康历史（每整点 8 站），模拟升级前已入库的 cells。
    store.ingest(source='primary', city='宽市', start=BASE, end=BASE + timedelta(hours=3),
                 records=rows(BASE, BASE + timedelta(hours=3), codes=codes),
                 observed_at=BASE + timedelta(hours=3, minutes=30))
    assert store.baseline_missing()
    assert store.expected_stations('primary', '宽市', now=BASE) is None
    # collect 第一轮就回填基线，随后被截断的切片才能识别出来。
    result = collect(wide_config(), now=BASE + timedelta(hours=7), root=tmp_path,
                     source_factory=lambda cfg: PartialSource(cfg, keep=1))
    assert not result['success'], '回填后应识别出截断响应'
    assert store.expected_stations('primary', '宽市', now=BASE + timedelta(hours=7)) >= 8

def test_station_workflows_are_registered_for_guangdong(monkeypatch):
    from app.lifecycle.scheduled import register_project_workflow_handlers
    from app.scheduled_tasks import workflow_tasks

    registered = []
    monkeypatch.setattr(workflow_tasks, "register_workflow_handler", lambda name, *args, **kwargs: registered.append(name))
    register_project_workflow_handlers("default")
    assert registered == []
    register_project_workflow_handlers("guangdong")
    assert registered == ["station_operation_daily_report", "station_operation_hourly_collect"]
