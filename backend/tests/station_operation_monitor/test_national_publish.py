"""国控离线站经总站全国发布平台核实：用假平台工厂，不联网。"""
import gzip
import json
from datetime import timedelta
from pathlib import Path

import pytest

from app.services.station_operation_monitor.core import MonitorStore, hour_key, hours, local_time
from app.services.station_operation_monitor.national_publish import (
    NationalPublishError, NationalPublishSource, resolve_codes)
from app.services.station_operation_monitor.runtime import collect, generate_report, verification_clause
from tests.station_operation_monitor.test_monitor import (
    BASE, FakeSource, _daily_template, config, hour_key_safe, ingest, rows)

PLATFORM={'name':'总站全国发布平台','role':'verification','base_url':'https://platform.invalid',
          'station_types':['国控']}
COMPLETE={'SO2':'7','NO2':'10','PM10':'20','CO':'0.6','O3':'30','PM2_5':'15'}
NO_DATA={key:'NA' for key in COMPLETE}


def _platform_label(hour):
    t=local_time(hour)
    return f'{t.year}年{t.month}月{t.day}日 {t.hour}时'


def platform_rows(hour,values):
    # A station from another province rides along in every snapshot: pairing goes by
    # the resolved platform code, never by the roster code.
    return [{'StationCode':'1377A','PositionName':'一站','Area':'测试市','CityCode':440100,
             'TimePointStr':_platform_label(hour),**values},
            {'StationCode':'1001A','PositionName':'万寿西宫','Area':'北京市','CityCode':110000,
             'TimePointStr':_platform_label(hour),**COMPLETE}]


class FakePlatform:
    """Stands in for the national publication platform: no network, no pacing."""
    calls=[]
    def __init__(self,by_hour,live=None,fail=None,fail_hours=()):
        self.by_hour,self.fail,self.live_calls=by_hour,fail,0
        self.fail_hours=set(fail_hours)
        self.live_rows=live if live is not None else next(iter(by_hour.values()),[])
    def live(self):
        if self.fail=='live':raise NationalPublishError('ConnectTimeout')
        self.live_calls+=1
        return self.live_rows
    def snapshot(self,hour):
        key=hour_key(hour);FakePlatform.calls.append(key)
        if self.fail=='snapshot' or key in self.fail_hours:raise NationalPublishError('ReadTimeout')
        return self.by_hour.get(key)


def unrecovered_provincial(store):
    """A goes dark for five hours, then uploads with o3 missing until the cutoff."""
    end=BASE+timedelta(days=1)
    absent={('A',h) for h in hours(BASE,BASE+timedelta(hours=5))}
    records=[r for r in rows(BASE,end) if ('A',r['timePoint']) not in absent]
    for record in records:
        if record['code']=='A' and record['timePoint'] in hours(BASE+timedelta(hours=5),end):
            record['o3']='—'
    ingest(store,BASE,end,records)
    return end


def verified_report(store,tmp_path,platform,**extra):
    """Report for the day after BASE with the platform standing in for the real one."""
    end=BASE+timedelta(days=1)
    cfg=dict(config(),sources=[{'name':'primary'},PLATFORM],**extra)
    result=generate_report(cfg,now=end+timedelta(minutes=30),root=tmp_path,refresh=False,
                           national_factory=lambda cfg:platform)
    return result,json.loads(Path(result['report_input_path']).read_text(encoding='utf-8'))


def test_national_platform_confirms_offline_hours_without_editing_them(tmp_path):
    """总站同样缺数：状态一致，条目的数字与结论都不变。"""
    FakePlatform.calls=[]
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(config()['stations'])
    end=BASE+timedelta(days=1)
    absent={('A',h) for h in hours(BASE,BASE+timedelta(hours=5))}
    ingest(store,BASE,end,rows(BASE,end,missing=absent))
    gap_end=hour_key_safe(BASE+timedelta(hours=5))
    by_hour={hour_key(h):platform_rows(h,COMPLETE if h>gap_end else NO_DATA) for h in hours(BASE,end)}
    platform=FakePlatform(by_hour)
    result,data=verified_report(store,tmp_path,platform)
    entry=data['entries'][0]
    assert entry['code']=='A' and entry['affected_hours']==5 and entry['recovered']
    assert entry['backfill_status']=='待回补' and entry['verification']['status']=='一致'
    assert entry['verification']['confirmed_offline_hours']==[hour_key_safe(BASE+timedelta(hours=n)) for n in (1,2,3,4,5)]
    assert result['national_verification']==[dict(code='A',name='一站',city='测试市',platform_code='1377A',status='一致',
        confirmed_offline_hours=5,platform_data_hours=0,platform_partial_hours=0,unverified_hours=0,recovered_on_platform=False)]
    # Already recovered on the provincial source: only the offline hours were asked about.
    assert len(FakePlatform.calls)==5 and platform.live_calls==1
    assert '独立发布源未接入' not in ''.join(data['limitations'])
    assert any('总站全国发布平台逐小时核实' in line for line in data['limitations'])
    assert verification_clause(result['national_verification'])=='总站平台核实：一站一致。'
    # Cross-check rows are kept apart from the provincial evidence and its run log.
    assert len(store.verification_cells('A','总站全国发布平台',BASE,end))==5
    with store.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM runs WHERE source=?',('总站全国发布平台',)).fetchone()[0]==0
        assert db.execute('SELECT COUNT(*) FROM cells WHERE source=?',('总站全国发布平台',)).fetchone()[0]==0
    # Raw answers travel with the report: the hour asked for, and the station's row in it.
    kept_path=Path(result['report_input_path']).parent/'national_publish.json.gz'
    with gzip.open(kept_path,'rt',encoding='utf-8') as handle:
        kept=json.load(handle)
    hour=hour_key_safe(BASE+timedelta(hours=3))
    assert kept['code_mapping']=={'A':'1377A'} and kept['snapshots'][hour]['rows']==2
    assert kept['snapshots'][hour]['stations']['1377A']['NO2']=='NA'


def test_national_platform_holding_the_whole_gap_marks_backfilled(tmp_path):
    """省平台缺的时段在总站整段齐全：标已回补并判已恢复，离线小时数与起止不变。"""
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(config()['stations'])
    end=unrecovered_provincial(store)
    gap_end=hour_key_safe(BASE+timedelta(hours=5))
    by_hour={hour_key(h):platform_rows(h,COMPLETE if h<=gap_end else NO_DATA) for h in hours(BASE,end)}
    result,data=verified_report(store,tmp_path,FakePlatform(by_hour))
    entry=data['entries'][0]
    assert entry['backfill_status']=='已回补' and entry['backfill_sources']==['总站全国发布平台']
    assert entry['recovered'] and entry['recovered_by']=='总站全国发布平台' and entry['unresolved_factors'] is None
    assert entry['affected_hours']==5 and entry['offline_end']==(BASE+timedelta(hours=5)).isoformat()
    assert entry['verification']['status']=='总站已有数据' and len(entry['verification']['platform_data_hours'])==5
    assert result['report_ready'] and result['national_verification'][0]['recovered_on_platform']


def test_national_platform_complete_hour_after_episode_proves_recovery(tmp_path):
    """事件后总站在窗口内出现六参数齐全的小时：只升级恢复，回补状态不动。"""
    FakePlatform.calls=[]
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(config()['stations'])
    end=unrecovered_provincial(store)
    complete_at={hour_key_safe(BASE+timedelta(hours=7))}
    by_hour={hour_key(h):platform_rows(h,COMPLETE if h in complete_at else NO_DATA) for h in hours(BASE,end)}
    result,data=verified_report(store,tmp_path,FakePlatform(by_hour))
    entry=data['entries'][0]
    assert entry['recovered'] and entry['recovered_by']=='总站全国发布平台'
    assert entry['backfill_status']=='待回补' and entry['verification']['status']=='一致'
    assert entry['verification']['first_complete_hour']==hour_key_safe(BASE+timedelta(hours=7))
    # Asking stops at the first complete hour instead of walking to the cutoff.
    assert FakePlatform.calls[-1]==hour_key_safe(BASE+timedelta(hours=7))


def test_national_platform_evidence_outlives_the_platform_retention(tmp_path):
    """总站只剩约24小时：昨天核实到的恢复今天问不到了，也不能退回持续跟进。"""
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(config()['stations'])
    end=unrecovered_provincial(store)
    complete_at={hour_key_safe(BASE+timedelta(hours=7))}
    by_hour={hour_key(h):platform_rows(h,COMPLETE if h in complete_at else NO_DATA) for h in hours(BASE,end)}
    assert verified_report(store,tmp_path,FakePlatform(by_hour))[1]['entries'][0]['recovered']
    live=[row for row in next(iter(by_hour.values())) if row['StationCode']=='1377A']
    # Next report: the code still resolves, but the platform serves none of the hours.
    result,data=verified_report(store,tmp_path,FakePlatform({},live=live))
    entry=data['entries'][0]
    assert entry['recovered'] and entry['recovered_by']=='总站全国发布平台'
    assert entry['verification']['status']=='一致' and entry['verification']['unverified_hours']==[]
    assert entry['verification']['first_complete_hour']==hour_key_safe(BASE+timedelta(hours=7))


def test_national_platform_partial_values_do_not_count_as_backfill(tmp_path):
    """总站只有部分因子的小时既不算齐全也不算缺数，如实分开记录。"""
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(config()['stations'])
    end=unrecovered_provincial(store)
    partial=dict(COMPLETE,O3='/')
    by_hour={hour_key(h):platform_rows(h,partial if h<=hour_key_safe(BASE+timedelta(hours=2)) else NO_DATA)
             for h in hours(BASE,end)}
    result,data=verified_report(store,tmp_path,FakePlatform(by_hour))
    entry=data['entries'][0]
    assert entry['verification']['status']=='总站部分有数据'
    assert len(entry['verification']['platform_partial_hours'])==2
    assert len(entry['verification']['confirmed_offline_hours'])==3
    assert not entry['recovered'] and entry['backfill_status']=='待回补'


def test_national_platform_unavailable_hours_are_unverified_not_missing(tmp_path):
    """超出平台保留期的小时不算缺数：状态未覆盖，条目原样保留。"""
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(config()['stations'])
    end=unrecovered_provincial(store)
    by_hour={hour_key(h):platform_rows(h,NO_DATA) for h in hours(BASE+timedelta(hours=5),end)}
    result,data=verified_report(store,tmp_path,FakePlatform(by_hour))
    entry=data['entries'][0]
    assert entry['verification']['status']=='未覆盖'
    assert entry['verification']['confirmed_offline_hours']==[] and len(entry['verification']['unverified_hours'])==5
    assert not entry['recovered'] and entry['backfill_status']=='待回补'
    assert result['national_verification'][0]['confirmed_offline_hours']==0


def test_one_unanswerable_hour_stays_unverified_without_failing_the_run(tmp_path):
    """单个小时问不到只让该小时不可核实，其余小时与条目照常得出核实结论。"""
    FakePlatform.calls=[]
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(config()['stations'])
    end=unrecovered_provincial(store)
    by_hour={hour_key(h):platform_rows(h,NO_DATA) for h in hours(BASE,end)}
    dead=hour_key_safe(BASE+timedelta(hours=3))
    result,data=verified_report(store,tmp_path,FakePlatform(by_hour,fail_hours={dead}))
    entry=data['entries'][0]
    assert entry['verification']['status']=='一致'
    assert entry['verification']['confirmed_offline_hours']==[
        hour_key_safe(BASE+timedelta(hours=n)) for n in (1,2,4,5)]
    assert entry['verification']['unverified_hours']==[dead]
    assert result['national_verification'][0]['status']=='一致'
    assert not any('核实未完成' in line for line in data['limitations'])
    # The dead hour did not stop the later offline hours from being asked.
    assert FakePlatform.calls[:5]==[hour_key_safe(BASE+timedelta(hours=n)) for n in (1,2,3,4,5)]


def test_hour_without_the_station_row_is_unverified_not_a_crash(tmp_path):
    """整点快照里没有该站行：按不可核实处理，不把整轮核实拖成失败。"""
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(config()['stations'])
    end=unrecovered_provincial(store)
    live=platform_rows(BASE,NO_DATA)
    by_hour={hour_key(h):[row for row in platform_rows(h,NO_DATA) if row['StationCode']!='1377A']
             for h in hours(BASE,end)}
    result,data=verified_report(store,tmp_path,FakePlatform(by_hour,live=live))
    entry=data['entries'][0]
    assert entry['verification']['status']=='未覆盖'
    assert len(entry['verification']['unverified_hours'])==5
    assert not entry['recovered'] and entry['backfill_status']=='待回补'
    assert not any('核实未完成' in line for line in data['limitations']) and result['report_ready']


def test_national_platform_failure_never_blocks_or_rewrites_the_report(tmp_path):
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(config()['stations'])
    unrecovered_provincial(store)
    result,data=verified_report(store,tmp_path,FakePlatform({},fail='live'))
    entry=data['entries'][0]
    assert result['report_ready'] and not entry['recovered'] and entry['backfill_status']=='待回补'
    assert entry['verification']=={'source':'总站全国发布平台','status':'核实失败','kind':'ConnectTimeout'}
    assert any('总站全国发布平台核实未完成（ConnectTimeout）' in line for line in data['limitations'])
    assert result['national_verification'][0]['status']=='核实失败'
    # A platform error mid-way keeps what the province established.
    end=BASE+timedelta(days=1)
    by_hour={hour_key(h):platform_rows(h,NO_DATA) for h in hours(BASE,end)}
    result,data=verified_report(store,tmp_path,FakePlatform(by_hour,fail='snapshot'))
    assert data['entries'][0]['verification']['kind']=='ReadTimeout' and result['report_ready']


def test_station_missing_from_platform_is_named_not_guessed(tmp_path):
    FakePlatform.calls=[]
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(config()['stations'])
    end=unrecovered_provincial(store)
    other=[{'StationCode':'1377A','PositionName':'别的站','Area':'测试市','CityCode':440100,
            'TimePointStr':_platform_label(h),**COMPLETE} for h in hours(BASE,end)]
    result,data=verified_report(store,tmp_path,FakePlatform({hour_key(h):other for h in hours(BASE,end)}))
    assert data['entries'][0]['verification']['status']=='平台无此站'
    assert result['national_verification'][0]['platform_code'] is None
    assert not data['entries'][0]['recovered'] and FakePlatform.calls==[]


def test_national_verification_only_asks_about_listed_national_entries(tmp_path):
    """省控条目和维护静默的国控站都不会去问总站。"""
    FakePlatform.calls=[]
    store=MonitorStore(tmp_path/'monitor.sqlite3');store.seed(config()['stations'])
    end=BASE+timedelta(days=1)
    absent={('B',h) for h in hours(BASE,BASE+timedelta(hours=5))}
    absent|={('A',h) for h in hours(BASE-timedelta(hours=3),BASE+timedelta(hours=7))}
    ingest(store,BASE-timedelta(hours=4),end,rows(BASE-timedelta(hours=4),end,missing=absent))
    platform=FakePlatform({hour_key(h):platform_rows(h,NO_DATA) for h in hours(BASE-timedelta(hours=4),end)})
    result,data=verified_report(store,tmp_path,platform,muted_stations=[{'code':'A','reason':'停机维护'}])
    assert [e['code'] for e in data['entries']]==['B'] and result['national_verification']==[]
    assert FakePlatform.calls==[] and platform.live_calls==0
    # Without the verification source configured nothing is asked either.
    (tmp_path/'other').mkdir();store=MonitorStore(tmp_path/'other'/'monitor.sqlite3');store.seed(config()['stations'])
    ingest(store,BASE,end,rows(BASE,end,missing={('A',h) for h in hours(BASE,BASE+timedelta(hours=5))}))
    result=generate_report(config(),now=end+timedelta(minutes=30),root=tmp_path/'other',refresh=False)
    assert result['national_verification']==[] and FakePlatform.calls==[]
    assert any('独立发布源未接入' in line for line in result['limitations'])


def test_platform_snapshot_for_another_hour_is_not_trusted():
    class Response:
        def __init__(self,payload):self.payload=payload
        def raise_for_status(self):pass
        def json(self):return self.payload
    class Session:
        def __init__(self,payload):self.payload=payload;self.asked=[]
        def post(self,url,**kwargs):
            self.asked.append(kwargs.get('data'));return Response(self.payload)
    row={'StationCode':'1377A','PositionName':'一站','TimePointStr':'2026年12月22日 20时',**COMPLETE}
    session=Session([row])
    source=NationalPublishSource(dict(PLATFORM),session=session)
    # The endpoint answers an out-of-retention hour with its newest snapshot.
    assert source.snapshot('2026-12-21T10:00:00+08:00') is None
    assert session.asked==[{'date':'2026-12-21 10:00'}]
    assert [r['StationCode'] for r in source.snapshot('2026-12-22T20:00:00+08:00')]==['1377A']
    assert session.asked[1]=={'date':'2026-12-22 20:00'}
    # An ASP.NET epoch stamp stands in when the text label is missing.
    session.payload=[{'StationCode':'1377A','TimePoint':'/Date(1797940800000)/'}]
    assert source.snapshot('2026-12-22T21:00:00+08:00') is None
    session.payload=[{'StationCode':'1377A'}]
    with pytest.raises(NationalPublishError) as caught:
        source.live()
    assert caught.value.kind=='bad_response'


def test_history_answer_without_the_hour_is_unavailable_not_a_platform_failure():
    """平台对超期或未发布的小时回空数组：该小时不可核实，不当成平台故障。"""
    class Response:
        def __init__(self,payload):self.payload=payload
        def raise_for_status(self):pass
        def json(self):return self.payload
    class Session:
        def __init__(self,payload):self.payload=payload
        def post(self,url,**kwargs):return Response(self.payload)
    source=NationalPublishSource(dict(PLATFORM),session=Session([]))
    # 2026-12-23 probe: a 12-22 04:00 request came back [] and used to abort the
    # whole cross-check as bad_response.
    assert source.snapshot('2026-12-22T04:00:00+08:00') is None
    with pytest.raises(NationalPublishError) as caught:
        source.live()
    assert caught.value.kind=='bad_response'


def test_platform_codes_pair_by_unique_name_inside_guangdong():
    """两套编码各自独立：只有省内唯一的站名才能配对。"""
    rows_=[{'StationCode':'1001A','PositionName':'广雅中学','CityCode':110000,'Area':'北京市'},
           {'StationCode':'1345A','PositionName':'广雅中学','CityCode':440100,'Area':'广州市'},
           {'StationCode':'3181A','PositionName':'市五中','Area':'巴中市'},
           {'StationCode':'1346A','PositionName':'市五中','Area':'广州市'},
           {'StationCode':'3305A','PositionName':'莲花','CityCode':440300,'Area':'深圳市'},
           {'StationCode':'1207A','PositionName':'莲花','CityCode':321200,'Area':'泰州市'},
           {'StationCode':'1365A','PositionName':'梅沙','Area':'深圳市'},
           {'StationCode':'1366A','PositionName':'梅沙','Area':'深圳市'}]
    stations=[{'code':'1001A','name':'广雅中学','city':'广州'},{'code':'1002A','name':'市五中','city':'广州'},
              {'code':'1431A','name':'莲花','city':'深圳'},{'code':'1026A','name':'梅沙','city':'深圳'},
              {'code':'1432A','name':'横岗','city':'深圳'}]
    assert resolve_codes(rows_,stations)=={'1001A':'1345A','1002A':'1346A','1431A':'3305A'}


def test_hourly_collect_never_calls_the_verification_source(tmp_path):
    from app.services.station_operation_monitor.runtime import load_config
    seen=[]
    class NamedSource(FakeSource):
        def __init__(self,cfg):super().__init__(cfg);seen.append(cfg['name'])
    cfg=dict(config(),sources=[{'name':'primary'},PLATFORM])
    now=BASE+timedelta(days=1,minutes=30)
    assert collect(cfg,now=now,root=tmp_path,source_factory=NamedSource)['success']
    assert set(seen)=={'primary'}
    for broken in (dict(PLATFORM,base_url=''),dict(PLATFORM,role='other')):
        path=tmp_path/'broken.json'
        path.write_text(json.dumps(dict(cfg,sources=[{'name':'primary'},broken])),encoding='utf-8')
        with pytest.raises(ValueError):load_config(path)


def test_verified_entry_keeps_the_business_template_wording(tmp_path):
    from docx import Document
    from app.services.station_operation_monitor.word import write_word
    entry=dict(code='1044A',city='佛山',name='三水监测站',type='国控',recovered=True,recovered_by='总站全国发布平台',
               offline_start='2026-12-22T04:00:00+08:00',offline_end='2026-12-22T09:00:00+08:00',
               affected_hours=5,window_affected_hours=5,carry_over=False,backfill_status='已回补',
               backfill_sources=['总站全国发布平台'],missing_parameters=['co','nO2','o3','pM10','pM2_5','sO2'],
               offline_spans=[],verification={'source':'总站全国发布平台','status':'总站已有数据'})
    data=dict(window_end='2026-12-22T10:00:00+08:00',report_ready=True,station_counts={'国控':122,'省控':163},
              entries=[entry],limitations=['x'])
    output=tmp_path/'日报.docx'
    write_word(data,{'template_path':str(_daily_template(tmp_path))},output)
    d=Document(output)
    all_text='\n'.join(p.text for p in d.paragraphs)+'\n'+'\n'.join(c.text for t in d.tables for r in t.rows for c in r.cells)
    assert '佛山市三水监测站：累计影响数据时长5小时，现已恢复正常，数据已回补。' in all_text
    # The platform name and codes stay in report_input.json, never in the report.
    assert '总站' not in all_text and '1377A' not in all_text


async def test_report_tool_summary_quotes_the_cross_check(tmp_path,monkeypatch):
    from app.services.station_operation_monitor import runtime, word
    from app.tools import create_global_tool_registry
    from app.project_config import load_project_context
    doc=tmp_path/'日报.docx';doc.write_bytes(b'word')
    pdf=tmp_path/'日报.pdf';pdf.write_bytes(b'%PDF-1.4')
    monkeypatch.setattr(runtime,'generate_report',lambda **kwargs:{'success':True,'report_ready':True,'word_path':str(doc),
        'national_verification':[{'code':'1044A','name':'三水监测站','status':'一致'}]})
    monkeypatch.setattr(word,'render_pdf_preview',lambda path:pdf)
    result=await create_global_tool_registry(load_project_context("guangdong")).get_tool("station_operation_daily").execute()
    assert result['status']=='success' and result['summary']=='日报已生成；总站平台核实：三水监测站一致。'
