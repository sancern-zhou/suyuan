"""证据包多行 JSON 落盘与 digest 摘要文件（Task: evidence package slimming）。"""
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from app.services import jiangsu_smart_event_digest as digest_module
from app.services import jiangsu_smart_event_store as store_module

from app.services.jiangsu_smart_event_digest import (
    DIGEST_MAX_CHARS,
    build_evidence_digest,
    ensure_evidence_digest,
)
from app.services.jiangsu_smart_event_store import (
    EVIDENCE_INDEX_NAME,
    JiangsuEventPackages,
    atomic_json,
    encoded,
    read_package_file,
    readable_encoded,
    write_package_dir,
)
from app.utils.path_config import format_agent_path, resolve_agent_path


def monitoring_source(rows: int) -> dict:
    data = [
        {"timePoint": f"2026-10-26 {hour:02d}:00:00", "pM10": str(50 + index), "pM2_5": "25",
         "sO2": "5", "nO2": "30", "co": "0.6", "o3": "80", "aqi": "60", "no": "1", "nOx": "30",
         "primaryPollutant": "PM2.5", "temperature": "18.0", "humidity": "70",
         "pressure": "1018.0", "windSpeed": "2.0", "windDirect": "75.0", "pM10_Mark": ""}
        for index, hour in enumerate([h % 24 for h in range(rows)])
    ]
    return {
        "status": "success", "record_count": rows,
        "summary": f"本站监测数据采集完成：小时数据（当天）{rows} 条。",
        "data": {"station_hour": {"success": True, "status": "success", "record_count": rows,
                                  "data": data}},
    }


def comparison_source(rows_per_station: int = 24) -> dict:
    data = [
        {"timePoint": f"2026-10-26 {hour:02d}:00:00", "code": "3104A", "stationCode": "3104A",
         "name": "泗阳奥体中心", "pM10": "55", "pM2_5": "33", "co": "0.7"}
        for hour in range(rows_per_station)
    ]
    data += [
        {"timePoint": f"2026-10-26 {hour:02d}:00:00", "code": "3103A", "stationCode": "3103A",
         "name": "泗阳生态公园", "pM10": "60", "pM2_5": "40", "co": "0.8"}
        for hour in range(rows_per_station)
    ]
    return {
        "status": "success", "record_count": len(data),
        "comparison_stations": [{"station_code": "3104A", "station_name": "泗阳奥体中心",
                                 "distance_km": 2.5, "is_nearest": True}],
        "regional_deltas": {
            "pollutant_order": ["PM10", "PM2.5", "SO2", "NO2", "CO", "O3"],
            "target_station": {"means": {"PM10": 60.0}},
            "nearby_stations": {"station_count": 1, "means": {"PM10": 55.0}},
            "city_rest_stations": {"station_count": 5, "means": {"PM10": 58.0}},
            "nearby_station_delta": {"PM10": 5.0},
            "nearby_station_delta_pct": {"PM10": 9.1},
            "same_city_delta": {"PM10": 2.0},
            "same_city_delta_pct": {"PM10": 3.4},
            "trend_comparison": {"PM10": {"aligned_hours": 12, "consistency": "一致",
                                          "direction_consistent": True, "nearby_direction": "上升",
                                          "pearson_correlation": 0.9, "target_direction": "上升"}},
            "event_hourly_alignment": [
                {"time": f"2026-10-26T{hour:02d}:00:00",
                 "target": {"PM10": 60.0, "PM2.5": 40.0}, "nearby": {"PM10": 55.0, "PM2.5": 33.0}}
                for hour in range(6)
            ],
        },
        "data": data,
    }


def sample_package() -> dict:
    return {
        "schema_version": "jiangsu_smart_event_evidence/v1",
        "event_id": "alarm:1",
        "status": "partial",
        "event_context": {"event_type": "疑似仪器故障", "primary_clue_tag": "偏差报警",
                          "site_id": "3103A", "site_name": "泗阳生态公园"},
        "time_windows": {"event": {"start": "2026-10-26 01:00:00", "end": "2026-10-26 01:00:00"},
                         "hour": {"start": "2026-10-26 01:00:00", "end": "2026-10-26 01:59:59"},
                         "day": {"start": "2026-10-25 19:00:00", "end": "2026-10-26 23:59:59"}},
        "profile": {"fetch": ["monitoring", "comparison"], "name": "仪器告警证据", "trigger": "instrument"},
        "gaps": [{"source": "video", "status": "unavailable", "reason": "原始视频线索接口尚未接入，暂不抓取。"}],
        "missing_sources": [],
        "source_status": {"monitoring": "success", "comparison": "success"},
        "collection_notes": ["小时监测数据按事件自然日抓取。"],
        "sources": {"monitoring": monitoring_source(12), "comparison": comparison_source(),
                    "weather": {"status": "empty", "record_count": 0}},
    }


# ---------------------------------------------------------------- 多行 JSON 序列化

def test_readable_encoded_roundtrip_matches_compact_encoded():
    value = {
        "b": [{"x": 1, "y": ["a", {"z": None}], "t": True}, {"x": 2}],
        "a": {"nested": {"list": [1, 2.5, "text"], "empty": [], "obj": {}}},
        "scalar": "文本|带竖线",
        "number": 3.14,
        "none": None,
        "int_keys": {"1": "coerced"},
    }
    assert json.loads(readable_encoded(value).decode("utf-8")) == json.loads(encoded(value).decode("utf-8"))
    assert json.loads(readable_encoded(value).decode("utf-8")) == value


def test_record_lists_are_written_one_record_per_line():
    payload = {
        "event_id": "alarm:1",
        "source": "monitoring",
        "data": {"station_hour": {"data": [{"a": 1, "b": "文本"}, {"a": 2, "b": "x"}],
                                  "meta": [1, 2, 3]}},
        "rows": [{"c": 1}, {"c": 2}],
        "scalars": [1, "two"],
        "empty_list": [],
        "empty_dict": {},
    }
    text = readable_encoded(payload).decode("utf-8")
    assert json.loads(text) == payload
    # 顶层记录列表：一行一条紧凑记录
    assert '\n{"c":1},\n{"c":2}\n' in text
    # 嵌套在字典里的记录列表同样逐行
    assert '\n{"a":1,"b":"文本"},\n{"a":2,"b":"x"}\n' in text
    # 非记录列表退回缩进排版，空容器保持单行
    assert "\n    1,\n    \"two\"\n  ]" in text
    assert '"empty_list": []' in text
    assert '"empty_dict": {}' in text


def test_atomic_json_readable_flag_switches_layout(tmp_path):
    path = tmp_path / "x.json"
    value = {"rows": [{"a": 1}, {"a": 2}]}
    atomic_json(path, value)
    assert path.read_bytes() == encoded(value)
    atomic_json(path, value, readable=True)
    assert path.read_bytes() == readable_encoded(value)
    assert json.loads(path.read_text(encoding="utf-8")) == value


# ---------------------------------------------------------------- digest 构建

def test_digest_is_deterministic_and_respects_cap():
    package = sample_package()
    # 折叠常量列后每行只有时间与数值，要 240 行才会超出一页
    package["sources"]["monitoring"] = monitoring_source(240)
    package["sources"]["acquisition_alarm"] = {
        "status": "success", "record_count": 90, "summary": "数采报警查询完成。",
        "data": [{"lauchTime": f"2026-10-26T{index % 24:02d}:{index % 60:02d}:00",
                  "resumeTime": "2026-10-26T23:59:00", "descriptionDE": f"告警内容 {index}",
                  "criticalLevelStr": "中等的", "source": "监测数据", "subCatalog": 736,
                  "processStatusStr": "未处理"} for index in range(90)],
    }
    entries = build_evidence_digest(package)
    assert [entry["name"] for entry in entries][0] == "digest-00-index"
    assert all(len(entry["text"]) <= DIGEST_MAX_CHARS for entry in entries)
    assert entries == build_evidence_digest(package)
    # 拆分分片带 -a/-b 后缀，且同一来源的分片编号一致
    names = [entry["name"] for entry in entries]
    assert "digest-01-monitoring-a" in names and "digest-01-monitoring-b" in names
    assert any(name.startswith("digest-03-acquisition_alarm") for name in names)
    # 行不丢弃：120 行监测全部出现在分片中
    body = "".join(entry["text"] for entry in entries if entry["name"].startswith("digest-01-monitoring"))
    for index in range(120):
        assert f"{50 + index}" in body


def test_digest_entry_files_and_index_manifest(tmp_path):
    folder = tmp_path / "events" / "x"
    index_path = write_package_dir(folder, sample_package(), with_digest=True)
    dir_path = index_path.parent
    index = json.loads(index_path.read_text(encoding="utf-8"))
    manifest = index["digest"]
    assert isinstance(manifest, list) and manifest
    names = [item["name"] for item in manifest]
    assert names[0] == "digest-00-index"
    assert "digest-01-monitoring" in names and any(name.startswith("digest-02-comparison") for name in names)
    for item in manifest:
        file_path = dir_path / f"{item['name']}.txt"
        assert file_path.exists()
        assert item["path"] == format_agent_path(file_path)
        assert item["chars"] == len(file_path.read_text(encoding="utf-8"))
        assert item["title"]
    entry_text = (dir_path / "digest-00-index.txt").read_text(encoding="utf-8")
    assert "## 来源与摘要文件" in entry_text
    assert "|monitoring（本站小时监测）|digest-01-monitoring.txt|success|12|" in entry_text
    assert "|comparison（区域对比与逐小时对齐）|digest-02-comparison-a.txt、digest-02-comparison-b.txt|" in entry_text
    # 原文位置写一次通用规则，不再逐行重复
    assert "sources/<来源名>.json → data" in entry_text
    assert "系统初判" not in entry_text


def test_package_digest_unchanged_by_new_layout(tmp_path):
    package = sample_package()
    expected = hashlib.sha256(encoded(package)).hexdigest()
    index_path = write_package_dir(tmp_path / "events" / "x", package, with_digest=True)
    assert index_path.parent.name == f"evidence-{expected}"
    # 重读再存（含 index 派生的 persisted_path/digest 键）落回同一内容寻址目录
    reloaded = read_package_file(index_path)
    assert write_package_dir(tmp_path / "events" / "x", dict(reloaded), with_digest=True) == index_path


def test_digest_is_opt_in_so_other_pipelines_do_not_pay_for_it(tmp_path):
    # 工单审核等链路也用 write_package_dir 落盘：默认不生成导读；只有智能事件的两个写入口打开
    package = sample_package()
    index_path = write_package_dir(tmp_path / "orders" / "x", package)
    assert not list(index_path.parent.glob("digest-*.txt"))
    assert "digest" not in json.loads(index_path.read_text(encoding="utf-8"))
    event = {"event_id": "alarm:1", "evidence_package": dict(package)}
    JiangsuEventPackages(tmp_path / "events" / "manifest.json").write_evidence_only(event)
    written = resolve_agent_path(event["evidence_package"]["persisted_path"])
    assert json.loads(written.read_text(encoding="utf-8"))["digest"][0]["name"] == "digest-00-index"
    assert (written.parent / "digest-00-index.txt").is_file()
    # 完整事件写入口同样带导读
    full = {"event_id": "alarm:2", "evidence_package": dict(package, event_id="alarm:2")}
    row = JiangsuEventPackages(tmp_path / "events" / "manifest.json").write_event(full)
    detail = json.loads(resolve_agent_path(row["_detail_ref"]).read_text(encoding="utf-8"))
    assert "digest" in json.loads(resolve_agent_path(detail["_evidence_ref"]).read_text(encoding="utf-8"))


def test_read_package_file_reassembles_sources_and_roundtrips(tmp_path):
    package = sample_package()
    index_path = write_package_dir(tmp_path / "events" / "x", package)
    restored = read_package_file(index_path)
    restored.pop("persisted_path", None)
    restored.pop("digest", None)
    assert restored == package
    index = json.loads(index_path.read_text(encoding="utf-8"))
    assert "data" not in index["sources"]["monitoring"]
    assert "regional_deltas" in index["sources"]["comparison"]


def test_digest_environment_omits_unmarked_rows_even_when_source_is_truncated():
    package = sample_package()
    package["sources"]["environment"] = {
        "status": "success", "record_count": 608,
        "data": {"tableData": [{"itemCode": "IA", "itemName": "IA", "timePoint": "2026-10-26 01:00",
                                "value": "0.000", "mark": ""}],
                 "chartData": [], "total": 608, "abnormal_mark_available": True},
    }
    entries = build_evidence_digest(package)
    environment_text = "".join(entry["text"] for entry in entries if "environment" in entry["name"])
    assert "动环查询摘要" in environment_text
    assert "0.000" not in environment_text and "|IA|" not in environment_text
    assert "未将" in environment_text or "不将" in environment_text


def test_digest_instrument_does_not_expand_normal_series():
    package = sample_package()
    package["sources"]["instrument_status"] = {
        "status": "success", "evidence_state": "success_no_abnormal", "record_count": 900,
        "summary": "仪器状态查询成功：覆盖 2 个参数，本次未发现异常。",
        "data": {"schema_version": "instrument_status_series/v1", "status": "success_no_abnormal",
                 "parameter_count": 2, "abnormal_count": 0, "raw_points": 900,
                 "five_minute": {"points": 864, "parameter_count": 2, "normal_parameter_count": 2,
                                 "abnormal_count": 0, "series": []},
                 "hour": {"points": 36, "parameter_count": 2, "normal_parameter_count": 2,
                          "abnormal_count": 0, "series": []}},
    }
    entries = {entry["name"]: entry["text"] for entry in build_evidence_digest(package)}
    text = "".join(value for key, value in entries.items() if "instrument_status" in key)
    assert "normal_parameter_count=2" in text
    assert "864" in text and "36" in text
    assert "无异常参数明细" in text
    assert "min=" not in text and "首值" not in text


def test_digest_instrument_keeps_only_abnormal_points():
    package = sample_package()
    package["sources"]["instrument_status"] = {
        "status": "success", "record_count": 2, "summary": "发现异常点。",
        "data": {"five_minute": {"points": 2, "parameter_count": 1, "abnormal_count": 1,
                                 "series": [{"p": "PM10", "param": "采样流量", "unit": "L/min",
                                             "abnormal": [{"t": "2026-10-26T01:05:00", "v": 0, "m": "L"}]}]}},
    }
    entries = {entry["name"]: entry["text"] for entry in build_evidence_digest(package)}
    text = "".join(value for key, value in entries.items() if "instrument_status" in key)
    assert "2026-10-26T01:05:00" in text and "L/min" in text and "L" in text
    assert "PM10" in text and "采样流量" in text


def test_digest_environment_omits_normal_and_unclassified_rows():
    package = sample_package()
    package["sources"]["environment"] = {
        "success": True, "status": "success", "evidence_state": "success_no_abnormal", "record_count": 0,
        "summary": "动环查询成功：返回 2 条，未发现非 N 标记异常。",
        "data": {"tableData": [], "normal_record_count": 2, "abnormal_mark_available": True},
        "metadata": {"raw_record_count": 2, "abnormal_record_count": 0, "normal_record_count": 2,
                    "abnormal_mark_available": True},
    }
    entries = {entry["name"]: entry["text"] for entry in build_evidence_digest(package)}
    text = "".join(value for key, value in entries.items() if "environment" in key)
    assert "返回 2 条" in text and "异常 0 条" in text
    assert "正常" not in text or "不将未采集" in text
    assert "30.1" not in text


def test_digest_comparison_reports_regional_deltas_verbatim():
    package = sample_package()
    entries = {entry["name"]: entry["text"] for entry in build_evidence_digest(package)}
    comparison_text = "\n".join(value for key, value in entries.items() if key.startswith("digest-02-comparison"))
    assert "9.1" in comparison_text  # nearby_station_delta_pct 原值
    assert "0.9" in comparison_text  # pearson_correlation 原值
    assert "重复读本站行" in comparison_text  # 与 monitoring 的重复由导读说明
    assert "2026-10-26T00:00:00" in comparison_text  # 对齐时次保留完整原始时间


# ---------------------------------------------------------------- 旧布局补写

def _write_old_layout(dir_path, package):
    """复刻旧版 write_package_dir 的单行紧凑布局。"""
    dir_path.mkdir(parents=True, exist_ok=True)
    atomic_json(dir_path / EVIDENCE_INDEX_NAME, {k: v for k, v in package.items() if k != "sources"} | {
        "sources": {name: {k: v for k, v in source.items() if k != "data"}
                    for name, source in package["sources"].items()}})
    for name, source in package["sources"].items():
        if "data" in source:
            atomic_json(dir_path / "sources" / f"{name}.json", {
                "event_id": package["event_id"], "source": name, "data": source["data"]})


def test_ensure_evidence_digest_backfills_old_layout_idempotently(tmp_path):
    package = sample_package()
    dir_path = tmp_path / "evidence-old"
    _write_old_layout(dir_path, package)
    before = (dir_path / EVIDENCE_INDEX_NAME).read_bytes()

    manifest = ensure_evidence_digest(dir_path, package)
    assert manifest and manifest[0]["name"] == "digest-00-index"
    assert manifest[0]["path"] == format_agent_path(dir_path / "digest-00-index.txt")
    # 采集口径不进导读（每轮必读），单独成页并在导读的来源表里可找到
    assert all(
        item["name"] in {"digest-00-index", "digest-01-monitoring", "digest-03-collection_notes"}
        or item["name"].startswith("digest-02-comparison")
        for item in manifest
    )
    assert any(item["name"] == "digest-03-collection_notes" for item in manifest)
    assert "小时监测数据按事件自然日抓取" in (dir_path / "digest-03-collection_notes.txt").read_text(encoding="utf-8")
    assert "小时监测数据按事件自然日抓取" not in (dir_path / "digest-00-index.txt").read_text(encoding="utf-8")
    assert len((dir_path / "digest-00-index.txt").read_text(encoding="utf-8")) == manifest[0]["chars"]
    # index.json 不被改动，包内容寻址不受影响
    assert (dir_path / EVIDENCE_INDEX_NAME).read_bytes() == before

    written = sorted(p.name for p in dir_path.iterdir())
    second = ensure_evidence_digest(dir_path, package)
    assert second == manifest
    assert sorted(p.name for p in dir_path.iterdir()) == written


def test_ensure_evidence_digest_returns_none_without_content(tmp_path):
    dir_path = tmp_path / "evidence-empty"
    dir_path.mkdir()
    assert ensure_evidence_digest(dir_path, {}) is None
    assert ensure_evidence_digest(dir_path, "not-a-package") is None
    assert list(dir_path.iterdir()) == []


def test_nonstandard_sources_preserve_content_and_statuses():
    package = {"event_context": "legacy", "sources": {
        "monitoring": {"status": "success", "data": "legacy-hour-data"},
        "comparison": {"status": "success", "regional_deltas": {
            "event_hourly_alignment": [{"time": "2026-12-12T00:00:00", "target": {}, "nearby": {"CO": 0.7}}]}},
        "weather": {"status": "success", "data": [{"unknown-key": "real-measurement"}, "mixed-record"]},
        "door": {"status": "empty", "data": ""},
        "video": {"status": "unavailable", "summary": "camera unavailable", "data": []},
        "custom": {"status": "failed", "error": "upstream failure", "data": []},
        "unwrapped": "legacy-source",
    }}
    original = deepcopy(package)
    entries = build_evidence_digest(package)
    text = "\n".join(entry["text"] for entry in entries)
    for value in ("legacy-hour-data", "real-measurement", "mixed-record", "empty", "unavailable",
                  "failed", "upstream failure", "legacy-source", "index.sources.comparison.regional_deltas", "0.7"):
        assert value in text
    assert not any("door" in entry["name"] for entry in entries)
    assert package == original
    assert entries == build_evidence_digest(package)


def test_long_fields_split_losslessly_and_index_maps_actual_files():
    marker = "".join(f"record-{i:05d}-中文" for i in range(1800))
    package = sample_package()
    package["collection_notes"] = [marker]
    package["sources"]["video"] = {"status": "success", "data": [{"summary": marker, "image_path": "images/test.png"}]}
    entries = build_evidence_digest(package)
    assert entries[0]["name"] == "digest-00-index"
    assert all(0 < len(entry["text"]) <= DIGEST_MAX_CHARS for entry in entries)
    assert all(max(map(len, entry["text"].splitlines())) < 2000 for entry in entries)
    index_text = "\n".join(e["text"] for e in entries if e["name"].startswith("digest-00-index"))
    names = {entry["name"] for entry in entries}
    links = re.findall(r"digest-[\w.-]+\.txt", index_text)
    assert links and all(link[:-4] in names for link in links)
    assert all(e["name"] + ".txt" in index_text for e in entries if not e["name"].startswith("digest-00-index"))
    video = "".join(e["text"].split("\n", 3)[-1] for e in entries if "video" in e["name"])
    video = re.sub(r"> 第 .*?\n|（续）|\n", "", video)
    assert marker in video
    assert "images/test.png" in video


def test_pre_event_door_and_video_records_are_highlighted():
    package = sample_package()
    package["time_windows"]["event"] = {"start": "2026-10-26 10:00:00", "end": "2026-10-26 11:00:00"}
    package["sources"]["door"] = {"status": "success", "record_count": 3, "data": {"list": [
        {"eventId": "d1", "personName": "李四", "eventTime": "2026-10-26 09:40:00",
         "eventName": "合法卡比对通过", "eventType": "successCard", "doorName": "站房门", "devName": "东门闸机"},
        {"eventId": "d2", "personName": "王五", "eventTime": "2026-10-26 08:00:00",
         "eventName": "按钮开门", "eventType": "infoOpenDoorByButton", "doorName": "站房门"},
        {"eventId": "d3", "personName": "赵六", "eventTime": "2026-10-26 12:00:00",
         "eventName": "合法卡比对通过", "eventType": "successCard", "doorName": "站房门"},
    ]}}
    package["sources"]["video"] = {"status": "success", "record_count": 2, "data": [
        {"alarm_id": 101, "event_type": "FaceStrange", "event_type_label": "人脸抓拍告警",
         "captured_at": "2026-10-26 09:30:00", "camera_name": "站房内摄像机", "image_available": True},
        {"alarm_id": 102, "event_type": "FaceStrange", "captured_at": "2026-10-26 07:30:00",
         "camera_name": "站房内摄像机", "image_available": False},
    ]}
    entries = build_evidence_digest(package)
    door_page = "\n".join(e["text"] for e in entries if "door" in e["name"])
    video_page = "\n".join(e["text"] for e in entries if "video" in e["name"])
    for page in (door_page, video_page):
        assert "前后6小时内的记录" in page
        assert "运维进站优先核验" in page
    assert "李四" in door_page and "09:40:00" in door_page
    # 多条线索时区分首条与末条；窗口取线索前后各 6 小时，凌晨的记录才落在窗口外。
    assert "首条线索前20分钟" in door_page and "末条线索后1小时" in door_page
    assert "首条线索前2小时" in door_page
    assert "人脸抓拍告警" in video_page and "09:30:00" in video_page
    assert "首条线索前2小时30分" in video_page
    # 窗口外的记录仍保留在完整明细表里（不因窗口过滤而丢失），也不进「前后 6 小时」段
    assert "王五" in door_page and "08:00:00" in door_page
    # 首页只留离线索最近的那条；多条线索时按首条线索前、触发前、触发后分开计数。
    index_text = "\n".join(e["text"] for e in entries if e["name"].startswith("digest-00-index"))
    assert ("线索前后6小时内：门禁3条（首条线索前2、触发后1；触发前最近 09:40:00 李四 合法卡比对通过，"
            "首条线索前20分钟；触发后最近 12:00:00 赵六 合法卡比对通过，末条线索后1小时）；"
            "抓拍2条（首条线索前2；触发前最近 09:30:00 抓拍，首条线索前30分钟）；"
            "在场记录跨越线索时刻") in index_text


def test_presence_summary_and_compliance_plan_columns():
    package = sample_package()
    package["time_windows"]["event"] = {"start": "2026-12-17 12:00:00", "end": "2026-12-17 12:00:00"}
    package["sources"]["door"] = {"status": "success", "record_count": 2, "data": {"list": [
        {"personName": "刘烨", "eventTime": "2026-12-17T09:54:02",
         "eventName": "acs.acs.eventType.successCard"},
        {"personName": None, "eventTime": "2026-12-17T10:49:16",
         "eventName": "acs.acs.eventType.infoOpenDoorByButton"},
    ]}}
    package["sources"]["video"] = {"status": "success", "record_count": 2, "data": [
        {"alarm_id": 1, "event_type": "FaceStrange", "event_type_label": "人脸抓拍告警",
         "captured_at": "2026-12-17 09:50:44", "camera_name": "站房门口人脸抓拍摄像机"},
        {"alarm_id": 2, "event_type": "FaceStrange", "event_type_label": "人脸抓拍告警",
         "captured_at": "2026-12-17 12:04:20", "camera_name": "站房门口人脸抓拍摄像机"},
    ]}
    package["sources"]["compliance"] = {"status": "success", "record_count": 1, "data": [
        {"workingOrderCode": "CH1", "id": 1, "stationCodeStr": "3093A", "orderTypeStr": "巡检单",
         "orderCreateTypeStr": "计划", "ruleTypeName": "周", "orderStatusStr": "处理中",
         "currentPointName": "运维复核", "workFlowStatusStr": "待分配",
         "createTime": "2026-12-17T09:55:06.553", "updateTime": "2026-12-17T11:04:55.303",
         "orderTitle": "计划任务单", "orderContent": "计划任务单"},
    ]}
    entries = build_evidence_digest(package)
    index_text = "\n".join(e["text"] for e in entries if e["name"].startswith("digest-00-index"))
    # 入口页给出的是代码对齐好的事实：每条进站记录、工单相对触发线索的先后。
    assert "## 在场与工单对齐" in index_text
    assert "触发线索时刻 12:00:00" in index_text
    assert "门禁 09:54:02 刘烨 刷卡（触发前2小时5分）" in index_text
    assert "门禁 10:49:16 无姓名 按钮开门（触发前1小时10分）" in index_text
    assert ("线索前后6小时内：门禁2条（触发前2；触发前最近 10:49:16 无姓名 按钮开门，触发前1小时10分）；"
            "抓拍2条（触发前1、后1；触发前最近 09:50:44 抓拍，触发前2小时9分；"
            "触发后最近 12:04:20 抓拍，触发后4分钟）；在场记录跨越线索时刻") in index_text
    assert "09:55:06 周巡检单（计划｜处理中｜运维复核） 触发前2小时4分创建，计划任务单" in index_text
    assert "不代表持续在场" in index_text
    compliance_page = "\n".join(e["text"] for e in entries if "compliance" in e["name"])
    assert "创建方式" in compliance_page and "计划" in compliance_page
    assert "周期" in compliance_page and "周" in compliance_page
    assert "流程状态" in compliance_page and "待分配" in compliance_page
    assert len(index_text) < 2000


def test_untriggered_mark_hours_remain_separate_from_trigger():
    package = sample_package()
    package["time_windows"]["event"] = {"start": "2026-12-17 22:00:00", "end": "2026-12-17 22:00:00"}
    rows = []
    for hour in range(13):
        row = {"timePoint": f"2026-12-17T{hour:02d}:00:00", "pM10": "50", "pM2_5": "25",
               "sO2": "5", "nO2": "30", "co": "0.6", "o3": "80", "aqi": "60",
               "pM10_Mark": "", "sO2_Mark": "", "nO2_Mark": "", "cO_Mark": ""}
        if hour == 11:
            row["sO2_Mark"] = "H"
            row["nO2_Mark"] = "H"
        if hour == 12:
            row["cO_Mark"] = "H"
        rows.append(row)
    package["sources"]["monitoring"] = {
        "status": "success", "record_count": len(rows),
        "data": {"station_hour": {"success": True, "status": "success", "record_count": len(rows), "data": rows}},
    }
    package["sources"]["door"] = {"status": "success", "record_count": 1, "data": {"list": [
        {"personName": "陈忠科", "eventTime": "2026-12-17T09:19:03",
         "eventName": "acs.acs.eventType.successCard"},
    ]}}
    package["sources"]["video"] = {"status": "success", "record_count": 2, "data": [
        {"alarm_id": 1, "event_type": "FaceStrange", "event_type_label": "人脸抓拍告警",
         "captured_at": "2026-12-17 10:09:13", "camera_name": "站房门口人脸抓拍摄像机"},
        {"alarm_id": 2, "event_type": "FaceStrange", "event_type_label": "人脸抓拍告警",
         "captured_at": "2026-12-17 12:38:41", "camera_name": "站房门口人脸抓拍摄像机"},
    ]}
    package["sources"]["compliance"] = {"status": "success", "record_count": 1, "data": [
        {"workingOrderCode": "CH2", "id": 2, "stationCodeStr": "3086A", "orderTypeStr": "巡检单",
         "orderCreateTypeStr": "计划", "ruleTypeName": "周", "orderStatusStr": "处理中",
         "currentPointName": "运维填写", "createTime": "2026-12-17T10:13:43.537",
         "orderTitle": "计划任务单", "orderContent": "计划任务单"},
    ]}
    entries = build_evidence_digest(package)
    index_text = "\n".join(e["text"] for e in entries if e["name"].startswith("digest-00-index"))
    # 异常标记时段与触发线索分开写：在场记录离触发 9 小时以上，当日有计划单也不算临近。
    assert "触发线索时刻 22:00:00" in index_text
    assert "监测标记（非已确认影响）：11:00 SO2/NO2 H；12:00 CO H" in index_text
    assert "线索前后6小时内无进站/抓拍记录（当日最近 12:38:41 抓拍，触发前9小时21分）" in index_text
    assert "在场记录跨越线索时刻" not in index_text
    assert "周巡检单（计划｜处理中｜运维填写） 触发前11小时46分创建，计划任务单" in index_text
    assert len(index_text) < 2000


def test_index_page_keeps_reasons_only_for_sources_without_a_page():
    """首页要留给「在场与工单对齐」：成功且已有摘要页的来源不再重复 summary，其余仍写原因。"""
    package = sample_package()
    package["sources"]["weather"] = {"status": "partial", "record_count": 12, "summary": "气象站 南通：12/24 小时",
                                     "data": [{"timePoint": "2026-12-18T00:00:00", "temperature": 1.1}]}
    package["sources"]["video"] = {"status": "failed", "summary": "源库连接失败", "data": []}
    entries = build_evidence_digest(package)
    index_text = "\n".join(e["text"] for e in entries if e["name"].startswith("digest-00-index"))
    rows = {line.split("|")[1]: line for line in index_text.splitlines() if line.startswith("|") and "（" in line}
    assert rows["monitoring（本站小时监测）"].rstrip().endswith("|success|12|—|")
    assert "summary=气象站 南通：12/24 小时" in rows["weather（城市气象小时序列）"]
    assert "summary=源库连接失败" in rows["video（安防告警记录（视频画面））"]
    # 摘要页首行仍带完整 summary，原因不丢。
    monitoring = "".join(e["text"] for e in entries if e["name"].startswith("digest-") and "monitoring" in e["name"])
    assert "summary=本站监测数据采集完成" in monitoring


def test_unrelated_work_order_created_after_trigger_is_aligned_on_index_page():
    """触发后运维到场并新建针对该报警的故障单：首页写出先后与工单对象，不因不是计划单而漏掉。"""
    package = sample_package()
    package["time_windows"]["event"] = {"start": "2026-12-17 22:00:00", "end": "2026-12-17 22:00:00"}
    package["sources"]["door"] = {"status": "success", "record_count": 2, "data": {"list": [
        {"personName": None, "eventTime": "2026-12-17T23:27:18", "eventName": "acs.acs.eventType.successCard"},
        {"personName": None, "eventTime": "2026-12-17T22:47:12", "eventName": "acs.acs.eventType.successCard"},
    ]}}
    package["sources"]["video"] = {"status": "success", "record_count": 1, "data": [
        {"alarm_id": 700035, "event_type": "FaceStrange", "event_type_label": "人脸抓拍告警",
         "captured_at": "2026-12-17 22:40:58", "image_available": True, "image_path": "backend/x/700035.jpg"},
    ]}
    package["sources"]["compliance"] = {"status": "success", "record_count": 1, "data": [
        {"workingOrderCode": "FA1", "orderTypeStr": "故障单", "orderCreateType": "Manual", "orderCreateTypeStr": "计划外",
         "orderStatusStr": "处理中", "currentPointName": "故障处理", "createTime": "2026-12-17T23:01:48.58",
         "orderTitle": "12.17射阳监测站no流量报警", "deviceInfo": "NO2分析仪（TE-42i）", "operationUnitName": "江苏苏力"},
    ]}
    entries = build_evidence_digest(package)
    index_text = "\n".join(e["text"] for e in entries if e["name"].startswith("digest-00-index"))
    assert "门禁2条、抓拍1条，22:40:58—23:27:18" in index_text
    # 首页写离触发最近的那条；更晚的进站记录仍逐条列在上方。
    assert ("线索前后6小时内：门禁2条（触发后2；触发后最近 22:47:12 无姓名 刷卡，触发后47分钟）；"
            "抓拍1条（触发后1；触发后最近 22:40:58 抓拍（有图），触发后40分钟）") in index_text
    assert "门禁 23:27:18 无姓名 刷卡（触发后1小时27分）" in index_text
    assert "在场记录跨越线索时刻" not in index_text
    assert ("23:01:48 故障单（计划外｜处理中｜故障处理｜江苏苏力） 触发后1小时1分创建，"
            "12.17射阳监测站no流量报警｜NO2分析仪（TE-42i）") in index_text
    assert len(index_text) < 2000


def test_missing_digest_publish_is_atomic_and_never_replaces_existing(tmp_path, monkeypatch):
    """内容一致的页不动：不重新链接，修改时间也不变。"""
    package = sample_package()
    entries = build_evidence_digest(package)
    preserved = tmp_path / (entries[1]["name"] + ".txt")
    preserved.write_text(entries[1]["text"], encoding="utf-8")
    before = preserved.stat().st_mtime_ns
    link = digest_module.os.link
    published = []

    def observe_link(source, destination):
        assert not destination.exists()
        assert source and destination.parent == tmp_path
        published.append(destination.name)
        return link(source, destination)

    monkeypatch.setattr(digest_module.os, "link", observe_link)
    ensure_evidence_digest(tmp_path, package)
    assert published[-1] == "digest-00-index.txt"
    assert preserved.stat().st_mtime_ns == before
    with ThreadPoolExecutor(max_workers=4) as pool:
        manifests = list(pool.map(lambda _: ensure_evidence_digest(tmp_path, package), range(8)))
    assert all(manifest == manifests[0] for manifest in manifests)
    assert len(list(tmp_path.iterdir())) == len(entries)


def test_stale_digest_pages_are_republished_when_rendering_changes(tmp_path, monkeypatch):
    """导读是代码渲染的视图：渲染规则改了，旧页必须让位，否则研判读到的还是旧视图。"""
    package = sample_package()
    entries = build_evidence_digest(package)
    stale = tmp_path / "digest-00-index.txt"
    stale.write_text("# 旧版导读\n", encoding="utf-8")
    replaced = []
    replace = digest_module.os.replace

    def observe_replace(source, destination):
        replaced.append(destination.name)
        return replace(source, destination)

    monkeypatch.setattr(digest_module.os, "replace", observe_replace)
    manifest = ensure_evidence_digest(tmp_path, package)
    assert replaced == ["digest-00-index.txt"]
    assert stale.read_text(encoding="utf-8") == entries[0]["text"]
    assert [item["name"] for item in manifest] == [entry["name"] for entry in entries]
    assert manifest[0]["chars"] == len(entries[0]["text"])
    # 再跑一遍内容一致：不再写盘
    before = stale.stat().st_mtime_ns
    replaced.clear()
    ensure_evidence_digest(tmp_path, package)
    assert not replaced and stale.stat().st_mtime_ns == before
    assert len(list(tmp_path.iterdir())) == len(entries)


def test_stale_page_held_by_a_reader_is_refreshed_on_a_later_call(tmp_path, monkeypatch):
    """旧页正被读者打开时 Windows 不允许替换：这次先留着，下次调用再换，不留临时文件。"""
    package = sample_package()
    entries = build_evidence_digest(package)
    stale = tmp_path / "digest-00-index.txt"
    stale.write_text("# 旧版导读\n", encoding="utf-8")
    replace = digest_module.os.replace

    def busy(source, destination):
        raise PermissionError(13, "being used by another process")

    monkeypatch.setattr(digest_module.os, "replace", busy)
    manifest = ensure_evidence_digest(tmp_path, package)
    assert stale.read_text(encoding="utf-8") == "# 旧版导读\n"
    assert manifest[0]["chars"] == len("# 旧版导读\n")
    assert all((tmp_path / f"{entry['name']}.txt").is_file() for entry in entries[1:])
    assert len(list(tmp_path.iterdir())) == len(entries)
    monkeypatch.setattr(digest_module.os, "replace", replace)
    ensure_evidence_digest(tmp_path, package)
    assert stale.read_text(encoding="utf-8") == entries[0]["text"]


def test_index_published_after_complete_sources_and_digests(tmp_path, monkeypatch):
    package = sample_package()
    original = store_module.atomic_json

    def observe(path, value, **kwargs):
        if path.name == "index.json":
            assert not path.exists()
            assert (path.parent / "sources" / "monitoring.json").exists()
            for item in value["digest"]:
                assert (path.parent / (item["name"] + ".txt")).is_file()
        return original(path, value, **kwargs)

    monkeypatch.setattr(store_module, "atomic_json", observe)
    write_package_dir(tmp_path, package, with_digest=True)


def test_failed_publication_can_retry_without_exposing_index(tmp_path, monkeypatch):
    package = sample_package()
    original = store_module.atomic_json

    def fail_source(path, value, **kwargs):
        if path.name == "comparison.json":
            raise OSError("source write failed")
        return original(path, value, **kwargs)

    monkeypatch.setattr(store_module, "atomic_json", fail_source)
    with pytest.raises(OSError, match="source write failed"):
        write_package_dir(tmp_path, package, with_digest=True)
    assert not list(tmp_path.glob("*/index.json"))
    monkeypatch.setattr(store_module, "atomic_json", original)
    restored = read_package_file(write_package_dir(tmp_path, package, with_digest=True))
    restored.pop("digest")
    restored.pop("persisted_path")
    assert restored == package


def test_concurrent_first_writes_publish_complete_packages(tmp_path):
    package = sample_package()
    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = list(pool.map(lambda _: write_package_dir(tmp_path, package, with_digest=True), range(12)))
    assert all(path == paths[0] for path in paths)
    restored = read_package_file(paths[0])
    for item in restored.pop("digest"):
        path = paths[0].parent / (item["name"] + ".txt")
        assert item["chars"] == len(path.read_text(encoding="utf-8"))
    restored.pop("persisted_path")
    assert restored == package
    assert all(path.suffix in (".txt", ".json") for path in paths[0].parent.rglob("*") if path.is_file())


def test_wide_nested_records_remain_pageable_without_data_loss():
    value = {"rows": [{"station": "A", "alarmLogs": [{"id": i, "message": "告警"} for i in range(400)]}]}
    text = readable_encoded(value).decode("utf-8")
    assert json.loads(text) == value
    assert max(map(len, text.splitlines())) < 2000
    assert len(text.splitlines()) > 400
    assert json.loads(readable_encoded({None: "null-key"})) == json.loads(encoded({None: "null-key"}))


def test_comparison_only_omits_verified_duplicate_target_values():
    package = sample_package()
    mine = package["sources"]["monitoring"]["data"]["station_hour"]["data"][0]
    duplicate = {**mine, "stationCode": "3103A"}
    changed = {**duplicate, "pM10": "999.321"}
    package["sources"]["comparison"]["data"] = [duplicate, changed]
    before = deepcopy(package)
    text = "\n".join(e["text"] for e in build_evidence_digest(package) if "comparison" in e["name"])
    assert "已省略 1 条重复本站记录" in text
    assert "999.321" in text
    assert "mg/m³" in text and "μg/m³" in text
    assert package == before


def test_instrument_environment_and_qc_show_only_abnormal_equipment_details():
    package = {"event_id": "data-check", "sources": {
        "instrument_status": {"status": "success", "data": {
            "hour": {"series": [{"p": "SO2", "param": "流量", "unit": "L/min", "n": 2,
                                 "abnormal": [{"t": "2026-12-12T01:00", "v": 4.56, "m": "D"}]}]},
            "five_minute": {"series": [{"p": "SO2", "param": "压力", "unit": "mmHg", "n": 12,
                                        "min": 1.23, "max": 7.89, "first_t": "t0", "last_t": "t1"}]}}},
        "environment": {"status": "success", "data": {"total": 2, "tableData": [
            {"timePoint": "2026-12-12 01:00", "stationName": "站甲", "itemCode": "IA", "value": -99, "mark": "F"},
            {"timePoint": "2026-12-12 02:00", "stationName": "站甲", "itemCode": "VA", "value": 220, "mark": "N"}]}},
        "qc_history": {"status": "success", "data": [{"id": "qc-001", "poll": "SO2", "qcResult": "不合格",
                                                      "rValue": 19.876, "unit": "μg/m³"}]},
        "monitoring": {"status": "empty", "data": ""},
    }}
    entries = build_evidence_digest(package)
    text = "\n".join(e["text"] for e in entries)
    for value in ("hour", "five_minute", "4.56", "L/min", "异常参数", "异常记录", "D",
                  "IA", "-99", "F", "qc-001", "不合格", "19.876", "μg/m³"):
        assert value in text
    for value in ("1.23", "7.89", "t0", "t1", "02:00", "220"):
        assert value not in text
    assert "digest-01-instrument_status" in {e["name"] for e in entries}
    assert not any("monitoring" in e["name"] for e in entries)


def test_unicode_line_separators_do_not_break_record_lines():
    value = {"rows": [{"text": "x\u0085y\u2028z\u2029last"}]}
    text = readable_encoded(value).decode("utf-8")
    assert json.loads(text) == value
    assert len([line for line in text.splitlines() if line.startswith("{\"text\"")]) == 1


# ---------------------------------------------------------------- 体积：只留承载事实的内容


def _text_of(package, fragment):
    return "\n".join(entry["text"] for entry in build_evidence_digest(package) if fragment in entry["name"])


def test_station_alarm_digest_lists_filtered_diagnostics_including_non_environment_rows():
    package = sample_package()
    package["sources"]["station_alarm"] = {
        "status": "success", "record_count": 2, "metadata": {"time_range": ["2026-12-20 02:00:00", "2026-12-21 02:00:00"]},
        "data": [{"station": {"station_code": "3011A"}, "result": {"alarmLogs": [
            {"alarmId": "a1", "alarmType": 5, "subCatalog": 1251, "alarmTime": "2026-12-20 19:00:00",
             "lastDetectTime": "2026-12-20 19:05:00", "resumeTime": "2026-12-21 03:00:00",
             "description": "重发表堆积", "alarmStatus": "未处理"},
            {"alarmId": "a2", "alarmType": 5, "subCatalog": 1216, "alarmTime": "2026-12-21 01:00:00",
             "description": "站房温度"},
        ]}}],
    }
    text = _text_of(package, "station_alarm")
    assert "重发表堆积" in text and "分类码" in text and "末次检测" in text
    assert "站房温度" in text


def test_constant_and_duplicate_columns_are_folded_not_dropped():
    package = sample_package()
    rows = [
        {"id": 1, "stationCode": "3103A", "stationName": "泗阳生态公园", "lauchTime": "2026-10-26T01:10:00",
         "lastDetectTime": "2026-10-26T01:10:00", "resumeTime": "2026-10-26T01:10:00",
         "descriptionDE": "NO污染物浓度值突变", "source": "监测数据", "processStatusStr": "未处理",
         "uId": "fdee8d4e037a497893c560e9b5239f21"},
        {"id": 2, "stationCode": "3103A", "stationName": "泗阳生态公园", "lauchTime": "2026-10-26T02:10:00",
         "lastDetectTime": "2026-10-26T02:10:00", "resumeTime": "2026-10-26T02:40:00",
         "descriptionDE": "总管静压突变", "source": "动环监控", "processStatusStr": "未处理",
         "uId": "561ce1cf0d0c4d64a466c240e57817a6"},
    ]
    package["sources"]["acquisition_alarm"] = {"status": "success", "record_count": 2, "data": rows}
    text = _text_of(package, "acquisition_alarm")
    # 每行相同的列只写一次；与另一列逐行相同的列注明"同"
    assert "站码=3103A（各行相同）" in text and "站名=泗阳生态公园（各行相同）" in text
    assert "处理状态=未处理（各行相同）" in text
    assert "末次检测同告警时间" in text
    # 恢复时间两行不同，必须留在表里
    assert "2026-10-26T02:40:00" in text
    assert "|站码|" not in text
    # uId 是接口主键，研判用不到，不进摘要
    assert "uId" not in text and "fdee8d4e" not in text


def test_gate_alarms_use_alarm_columns_without_null_fields():
    package = sample_package()
    alarm = {"bsdIntellectAlarmHandle": None, "cityCode": None, "cityName": None, "criticalLevelStr": "严重的",
             "descriptionDE": "CO监测设备离线", "id": 94839, "imgPath": None,
             "lauchTime": "2026-10-26T13:01:56", "resumeTime": "2026-10-26T13:47:06", "source": "监测数据",
             "uId": "16a0c4721f7448d9a38666590e4c20da"}
    span = {"first_t": "2026-10-26T00:00:00", "last_t": "2026-10-26T13:00:00"}
    package["sources"]["instrument_status"] = {
        "status": "success", "record_count": 3564,
        "metadata": {"endpoint": "airdata/MoniterHData/GetMoniterStationDataListAsync",
                     "queried_at": "2026-10-26T14:00:00", "projection": "instrument_status_series/v1",
                     "raw_record_count": 3564, "record_count": 3564},
        "gate": {"alarm_count": 1, "alarms": [alarm], "available": True, "pollutants": ["CO"],
                 "rule": "700 < subCatalog < 800"},
        "data": {"hour": {"station_code": "3103A", "points": 28, "series": [
            {"p": "CO", "param": "采样流量", "unit": "l/min", "n": 14, "min": 0.021, "max": 0.347,
             "mean": 0.1581, "first": 0.347, "last": 0.021, **span},
            {"p": "CO", "param": "采样压力", "unit": "mmHg", "n": 14, "min": 762.825, "max": 766.7,
             "mean": 764.9786, "first": 764.075, "last": 762.825, **span}]}},
    }
    text = _text_of(package, "instrument_status")
    # 触发采集的告警事实保留，接口原始字段里的空值和主键不保留
    assert "|94839|2026-10-26T13:01:56|2026-10-26T13:47:06|CO监测设备离线|严重的|监测数据|" in text
    assert "bsdIntellectAlarmHandle" not in text and "imgPath" not in text and "16a0c472" not in text
    # 采集溯源（接口、查询时间、重复的条数）不进摘要；投影类型和原始行数保留
    assert "endpoint" not in text and "queried_at" not in text
    assert '"projection":"instrument_status_series/v1"' in text and '"raw_record_count":3564' in text
    # 正常仪器参数只保留摘要，不展开跨度、量程和首末值。
    assert span["first_t"] not in text and span["last_t"] not in text
    assert "无异常参数明细" in text
    assert "0.021" not in text and "764.9786" not in text


def test_trend_stats_and_alignment_are_tables_with_every_value():
    text = _text_of(sample_package(), "comparison")
    assert "|污染物|本站方向|邻站方向|相关系数|对齐小时|一致性|方向一致|" in text
    assert "|PM10|上升|上升|0.9|12|一致|True|" in text
    # 逐小时对齐：每个小时一行，本站与邻站的污染物各一列，数值不变
    assert "|时间|本站 PM10|邻站 PM10|本站 PM2.5|邻站 PM2.5|" in text
    assert "|2026-10-26T00:00:00|60|55|40|33|" in text


def test_alignment_without_neighbours_and_trend_without_data_stay_compact():
    package = sample_package()
    comparison = package["sources"]["comparison"]
    comparison["regional_deltas"].update(
        nearby_stations={"station_count": 0, "status": "empty"},
        event_hourly_alignment=[{"time": "2026-10-26T00:00:00", "target": {"PM10": 60.0}, "nearby": {}},
                                {"time": "2026-10-26T01:00:00", "target": {"PM10": 61.0}},
                                {"time": "2026-10-26T02:00:00", "target": {}, "nearby": {}}],
        trend_comparison={p: {"aligned_hours": 0, "consistency": "数据不足", "direction_consistent": False,
                              "nearby_direction": "数据不足", "pearson_correlation": None,
                              "target_direction": "数据不足"} for p in ("PM10", "PM2.5")})
    text = _text_of(package, "comparison")
    # 没有邻站：对齐表只列本站，空的邻站侧不占列
    assert "|时间|本站 PM10|" in text and "|2026-10-26T01:00:00|61|" in text
    assert "邻站 PM10" not in text
    # 两侧都缺测的小时留一行时间，不退回逐行 JSON
    assert "|2026-10-26T02:00:00|—|" in text
    assert '{"time"' not in text
    assert "station_count=0" in text
    # 六项趋势统计完全一样时一句写完
    assert "PM10、PM2.5（2 项）各项相同：本站方向=数据不足" in text
    assert "（各项相同）" not in text


def test_index_windows_are_compact_and_gap_source_is_kept():
    entries = build_evidence_digest(sample_package())
    index_text = "\n".join(e["text"] for e in entries if e["name"].startswith("digest-00-index"))
    assert ("time_windows：事件窗口 2026-10-26 01:00:00—2026-10-26 01:00:00；"
            "取证窗口 2026-10-26 01:00:00—2026-10-26 01:59:59；"
            "合规自然日 2026-10-25 19:00:00—2026-10-26 23:59:59") in index_text
    assert '"source":"video"' in index_text  # 缺口属于哪个来源是事实，不能当溯源字段去掉
    assert "required_sources" not in index_text


def test_pages_reference_each_other_with_the_text_suffix():
    package = sample_package()
    package["sources"]["monitoring"] = monitoring_source(240)
    entries = build_evidence_digest(package)
    text = "\n".join(entry["text"] for entry in entries)
    assert ".md" not in text
    assert re.search(r"续见 digest-01-monitoring-[a-z]\.txt", text)


def test_station_weather_shares_the_hourly_table():
    package = sample_package()
    for index, row in enumerate(package["sources"]["monitoring"]["data"]["station_hour"]["data"]):
        row["humidity"] = str(60 + index)
    text = _text_of(package, "monitoring")
    # 气象与污染物是同一个 timePoint：并进小时表，时间列只写一次
    assert "本站气象伴测" not in text
    assert "|时间|PM10|湿度%|" in text
    assert "|2026-10-26 03:00:00|53|63|" in text
    assert text.count("|2026-10-26 03:00:00") == 1
    # 逐行相同的气象列照样折成说明，不占表宽
    assert "气温℃=18.0（各行相同）" in text and "风向°=75.0（各行相同）" in text


def test_entry_page_lists_every_source_once_and_stays_short():
    package = sample_package()
    package["sources"].update({
        "instrument_status": {"status": "skipped", "record_count": 0,
                              "summary": "事件时段未命中目标污染物的仪器告警，未抓取仪器状态。",
                              "gate": {"alarm_count": 0, "available": True, "lookback_days": 7}},
        "acquisition_alarm": {"status": "success", "record_count": 1,
                              "summary": "数采报警查询完成：保留 1 条诊断告警，过滤 69 条非诊断性系统告警。",
                              "data": [{"id": 94664, "lauchTime": "2026-10-26T00:46:08", "resumeTime": "2026-10-26T00:46:33",
                                        "descriptionDE": "O3监测设备离线", "criticalLevelStr": "严重的",
                                        "source": "监测数据", "subCatalog": 705}]},
        "compliance": {"status": "empty", "record_count": 0, "summary": "工单查询完成：按条件筛选获取 0 条记录。"},
        "door": {"status": "empty", "record_count": 0, "summary": "门禁记录查询完成：返回 0 条记录。"},
    })
    entries = build_evidence_digest(package)
    index_text = "\n".join(e["text"] for e in entries if e["name"].startswith("digest-00-index"))
    # 每个来源一行：名称、内容标题、摘要文件、状态、记录数、原因各出现一次；没有摘要页的来源也列出
    assert "|monitoring（本站小时监测）|digest-01-monitoring.txt|success|12|" in index_text
    assert "|instrument_status（仪器状态量程与异常点）|—|skipped|0|summary=事件时段未命中目标污染物的仪器告警，未抓取仪器状态。|" in index_text
    assert "|acquisition_alarm（数采诊断告警明细）|digest-03-acquisition_alarm.txt|success|1|" in index_text
    assert "|door（门禁进出记录）|—|empty|0|" in index_text
    assert "|采集口径说明（collection_notes）|digest-04-collection_notes.txt|—|—|—|" in index_text
    # 未采集来源的判定条件属于采集口径：写在采集口径页，导读里只有一句原因
    assert "sources.instrument_status.gate=" not in index_text
    notes_text = "".join(e["text"] for e in entries if "collection_notes" in e["name"])
    assert "## 本次未采集来源的判定条件" in notes_text and "sources.instrument_status.gate=" in notes_text
    # 导读每轮必读：全部来源都在时也要低于 read_file 开始附带“仅展示前 N 行”提示的 2000 字符
    assert len(index_text) < 2000
    # 包里没有采集口径说明时，只要有未采集来源，判定条件也要有页可查
    package.pop("collection_notes")
    names = [e["name"] for e in build_evidence_digest(package) if "collection_notes" in e["name"]]
    assert len(names) == 1


def test_instrument_digest_separates_total_and_abnormal_points_with_runs():
    package = sample_package()
    package["sources"]["instrument_status"] = {
        "status": "success", "record_count": 3627, "summary": "发现异常点。",
        "data": {
            "abnormal_count": 102, "parameter_count": 2, "raw_points": 3627, "status": "abnormal",
            "five_minute": {"points": 3348, "parameter_count": 2, "abnormal_count": 98, "series": [
                {"p": "PM10", "param": "采样流量", "unit": "L/min", "n": 108,
                 "first_t": "2026-12-21T01:00:00", "last_t": "2026-12-21T09:55:00",
                 "abnormal": [
                     *({"t": f"2026-12-21T{hour:02d}:00:00", "v": "0.000", "m": "L"} for hour in range(1, 7)),
                     *({"t": f"2026-12-21T{6 + minute // 60:02d}:{minute % 60:02d}:00", "v": "0.000", "m": "L"}
                       for minute in range(10, 240, 5)),
                 ]},
                {"p": "PM10", "param": "脉冲频率", "unit": "—", "n": 108,
                 "first_t": "2026-12-21T01:00:00", "last_t": "2026-12-21T09:55:00",
                 "abnormal": [{"t": f"2026-12-21T{6 + minute // 60:02d}:{minute % 60:02d}:00", "v": 0, "m": "L"}
                               for minute in range(10, 240, 5)]},
            ]},
            "hour": {"points": 279, "parameter_count": 2, "abnormal_count": 4, "series": [
                {"p": "PM10", "param": "采样流量", "unit": "L/min", "n": 9,
                 "first_t": "2026-12-21T01:00:00", "last_t": "2026-12-21T09:00:00",
                 "abnormal": [{"t": "2026-12-21T08:00:00", "v": "0.000000", "m": "L"},
                               {"t": "2026-12-21T09:00:00", "v": "0.000", "m": "L"}]},
            ]},
        },
    }
    text = _text_of(package, "instrument_status")
    assert "采样点数=108" in text and "异常点数=52" in text
    assert "异常起止=2026-12-21T01:00:00~2026-12-21T09:55:00" in text
    assert ("离散 6点（2026-12-21T01:00:00、2026-12-21T02:00:00、2026-12-21T03:00:00、"
            "2026-12-21T04:00:00、2026-12-21T05:00:00、2026-12-21T06:00:00）") in text
    assert "连续 2026-12-21T06:10:00~2026-12-21T09:55:00（46点）" in text
    # 脉冲频率的查询范围从 01:00 开始，但异常从 06:10 开始；查询起止与异常起止分开写明。
    assert "param=脉冲频率" in text and "异常点数=46" in text
    assert "异常起止=2026-12-21T06:10:00~2026-12-21T09:55:00" in text
    assert "查询起止=2026-12-21T01:00:00~2026-12-21T09:55:00" in text
    # 小时粒度也区分总点数与异常点数（9 点中异常 2 点），连续 08:00~09:00。
    assert "采样点数=9" in text and "异常点数=2" in text
    assert "连续 2026-12-21T08:00:00~2026-12-21T09:00:00（2点" in text


def test_instrument_abnormal_facts_precede_gate_alarms_and_repeats_are_grouped():
    package = sample_package()
    alarms = [
        {"id": 100 + index, "lauchTime": f"2026-12-{15 + index % 5:02d}T08:14:27",
         "lastDetectTime": f"2026-12-{15 + index % 5:02d}T15:16:07", "resumeTime": "1900-01-01T00:00:00",
         "descriptionDE": "其他监测设备离线", "criticalLevelStr": "严重的", "source": "监测数据",
         "subCatalog": 708, "processStatusStr": "未处理"}
        for index in range(30)
    ]
    alarms.append({"id": 999, "lauchTime": "2026-12-21T07:04:09", "lastDetectTime": "2026-12-21T07:04:09",
                   "descriptionDE": "跨度检查：不合格，相对误差超警告限", "criticalLevelStr": "严重的",
                   "source": "监测数据", "subCatalog": 783, "processStatusStr": "未处理"})
    package["sources"]["instrument_status"] = {
        "status": "success", "record_count": 3627,
        "gate": {"alarm_count": len(alarms), "alarms": alarms, "available": True},
        "data": {"five_minute": {"series": [
            {"p": "PM10", "param": "采样流量", "unit": "L/min", "n": 108,
             "abnormal": [{"t": "2026-12-21T06:10:00", "v": "0.000", "m": "L"},
                           {"t": "2026-12-21T06:15:00", "v": "0.000", "m": "L"}]},
        ]}},
    }
    text = _text_of(package, "instrument_status")
    assert text.index("异常参数") < text.index("触发采集的仪器告警")
    assert "共 31 条，按告警内容分组汇总" in text
    assert "其他监测设备离线：30 条" in text and "ID首末=100、129" in text
    assert "跨度检查：不合格" in text and "|999|2026-12-21T07:04:09|" in text
    # 大量重复告警不逐条展开：只保留一条分组摘要和单条明细。
    assert text.count("其他监测设备离线") == 1


def test_digest_keeps_time_only_rows_after_constant_column_fold():
    package = sample_package()
    package["sources"]["acquisition_alarm"] = {
        "status": "success", "record_count": 2,
        "data": [
            {"id": 1, "lauchTime": "2026-12-21T00:31:00", "descriptionDE": "总管静压突变",
             "criticalLevelStr": "一般的", "source": "动环监控", "processStatusStr": "未处理"},
            {"id": 2, "lauchTime": "2026-12-21T06:51:00", "descriptionDE": "总管静压突变",
             "criticalLevelStr": "一般的", "source": "动环监控", "processStatusStr": "未处理"},
        ],
    }
    text = _text_of(package, "acquisition_alarm")
    # 折完只剩时间列时也不能丢：两条不同时间的告警必须都在摘要里。
    assert "2026-12-21T00:31:00" in text and "2026-12-21T06:51:00" in text


def test_grouped_alarm_ids_are_sparse_not_implicit_ranges():
    package = sample_package()
    package["sources"]["acquisition_alarm"] = {
        "status": "success", "record_count": 30,
        "data": [
            *({"id": 67046 if index == 0 else 67076, "lauchTime": "2026-12-21T07:04:09",
               "descriptionDE": "跨度检查：不合格，相对误差超警告限", "criticalLevelStr": "严重的",
               "source": "监测数据", "processStatusStr": "未处理"} for index in range(2)),
            *({"id": 100 + index, "lauchTime": "2026-12-21T08:14:36",
               "descriptionDE": "其他监测设备离线", "criticalLevelStr": "严重的",
               "source": "监测数据", "processStatusStr": "未处理"} for index in range(28)),
        ],
    }
    text = _text_of(package, "acquisition_alarm")
    # 跨度检查组只有 67046、67076 两个 ID；中间 67047-67075 不属于该组，不能写成连续区间。
    assert "ID首末=67046、67076" in text
    assert "67046~67076" not in text
    assert "其他监测设备离线：28 条" in text and "ID首末=100、127" in text


def test_grouped_alarm_separates_unrecovered_sentinel_from_real_recovery():
    package = sample_package()
    package["sources"]["instrument_status"] = {
        "status": "success",
        "record_count": 15,
        "gate": {"alarms": [
            *({"id": index, "lauchTime": "2026-12-20T08:14:28", "lastDetectTime": "2026-12-21T07:21:23",
               "resumeTime": "1900-01-01T00:00:00", "descriptionDE": "其他监测设备离线",
               "criticalLevelStr": "严重的", "source": "监测数据", "subCatalog": 708,
               "processStatus": "0", "processStatusStr": "未处理", "warningStatus": "0"}
              for index in range(1, 15)),
            {"id": 99, "lauchTime": "2026-12-20T08:14:28", "lastDetectTime": "2026-12-21T07:21:23",
             "resumeTime": "2026-12-21T08:13:26", "descriptionDE": "其他监测设备离线",
             "criticalLevelStr": "严重的", "source": "监测数据", "subCatalog": 708,
             "processStatus": "0", "processStatusStr": "未处理", "warningStatus": "1"},
        ]},
        "data": {"five_minute": {"series": []}},
    }
    text = _text_of(package, "instrument_status")
    lines = [line for line in text.splitlines() if "其他监测设备离线" in line]
    # 分组摘要只列 14 条未恢复记录；具有真实恢复时间的 ID=99 保持单条明细。
    assert len(lines) == 2
    assert any("其他监测设备离线：14 条" in line and "恢复状态=未恢复" in line
               and "ID首末=1、14" in line for line in lines)
    assert any("|99|2026-12-20T08:14:28|" in line and "2026-12-21T08:13:26" in line
               and "其他监测设备离线" in line for line in lines)
    assert all("恢复时间=1900-01-01" not in line for line in lines)


def test_panorama_distinguishes_mark_and_alarm_times():
    from app.services.jiangsu_smart_event_digest import build_evidence_digest

    day = "2026-12-22T"
    sources = {
        "door": {"data": {"list": [{"eventTime": day + t} for t in ("09:06:17", "11:15:36")]}},
        "video": {"data": [{"captured_at": day + t} for t in ("09:02:08", "09:19:07", "16:01:33")]},
        "monitoring": {"data": {"station_hour": {"data": [{"timePoint": day + "10:00:00", "sO2_Mark": "H"}]}}},
        "acquisition_alarm": {"data": [{"lauchTime": day + "11:05:00", "descriptionDE": "设备离线",
                                        "resumeTime": "1900-01-01T00:00:00"}]},
    }
    package = {"sources": sources, "time_windows": {"event": {"start": day + "13:00:00", "end": day + "14:00:00"}}}
    text = build_evidence_digest(package)[0]["text"]
    assert "较首个标记提前53分43秒" in text and "较首告提前1小时44分24秒" in text
    assert "较末告提前2小时44分24秒" in text
    assert text.count("抓拍至") == 2 and "恢复：设备离线" not in text
    assert "合规运维核查" not in text
