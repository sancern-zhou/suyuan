"""在场与工单相对线索时刻的对齐：导读首页与提交复核共用同一份事实。

判定表（2026-12-20：线索前后 6 小时为临近时段；计划工单/故障单非必须，工单常为事后补录）：
临近时段内有门禁或抓拍在场记录→先按合规运维核查（含触发后到场处置）；无在场记录→不下提示；
离首末线索超过 6 小时的进站不解释本次触发；只有写明具体反证（不能只写无工单/无作业记录）才允许不改判。
"""
import json

from app.services import jiangsu_smart_event_presence as presence

DOOR = {"status": "success", "data": {"list": [
    {"personName": "王亚运", "eventTime": "2026-12-18T09:53:26", "eventName": "acs.acs.eventType.successCard"},
]}}
VIDEO = {"status": "success", "data": [
    {"alarm_id": 1, "captured_at": "2026-12-18 11:59:53", "event_type": "FaceStrange", "image_path": "backend/x/1.jpg"},
    {"alarm_id": 2, "captured_at": "2026-12-18 12:29:09", "event_type": "FaceStrange"},
]}
PLAN_ORDER = {"status": "success", "data": [
    {"workingOrderCode": "CH1", "ruleTypeName": "季度", "orderTypeStr": "巡检单",
     "orderCreateTypeStr": "计划", "createTime": "2026-12-18T10:23:57.433",
     "orderStatusStr": "处理中", "currentPointName": "运维填写", "orderTitle": "计划任务单",
     "operationUnitName": "隆力德"},
]}
FAULT_ORDER_AFTER_TRIGGER = {"status": "success", "data": [
    {"workingOrderCode": "FA1", "orderTypeStr": "故障单", "orderCreateTypeStr": "计划外",
     "orderStatusStr": "处理中", "currentPointName": "故障处理", "createTime": "2026-12-18T12:40:00.00",
     "orderTitle": "NO 流量报警", "deviceInfo": "NO2分析仪（TE-42i）", "operationUnitName": "江苏苏力"},
]}
EMPTY = {"status": "empty", "data": []}


def package(start="2026-12-18 12:00:00", end=None, **sources):
    return {
        "time_windows": {"event": {"start": start, "end": end or start}},
        "sources": {"door": DOOR, "video": VIDEO, "compliance": PLAN_ORDER, **sources},
    }


def review(alignment, event_type="疑似仪器故障", compliance="不能解释", note=None, rebuttals=None):
    return presence.review_problem(alignment, event_type=event_type, compliance=compliance, note=note, rebuttals=rebuttals)


def test_align_marks_nearest_records_and_order_relative_to_trigger():
    alignment = presence.align(package()["sources"], package())
    assert presence.window_text() == "6小时"
    assert [item.at.strftime("%H:%M:%S") for item in alignment.near] == ["09:53:26", "11:59:53", "12:29:09"]
    assert alignment.covers_window
    # 放宽到线索前后 6 小时：进站后两个多小时才触发也算临近
    assert alignment.relation(alignment.presence[0].at) == "触发前2小时6分"
    assert alignment.relation(alignment.captures_near[0].at) == "触发前7秒"
    assert alignment.relation(alignment.captures_near[1].at) == "触发后29分钟"
    order = alignment.orders[0]
    assert order.planned and order.created_at.strftime("%H:%M:%S") == "10:23:57"
    assert alignment.relation(order.created_at) == "触发前1小时36分"


def test_multi_clue_window_names_first_and_last_clue():
    alignment = presence.align(package()["sources"], package(start="2026-12-18 10:00:00", end="2026-12-18 11:00:00"))
    # 线索窗口前后各 6 小时：首条线索前的进站与末条线索后的抓拍都算临近
    assert [item.at.strftime("%H:%M:%S") for item in alignment.near] == ["09:53:26", "11:59:53", "12:29:09"]
    # 单条线索说「触发」，多条线索区分首条与末条
    assert alignment.relation(alignment.presence[0].at) == "首条线索前6分钟"
    assert alignment.relation(alignment.captures_near[0].at) == "末条线索后59分钟"
    assert alignment.relation(alignment.captures_near[1].at) == "末条线索后1小时29分"


def test_door_record_alone_points_to_compliance():
    """6 小时内有门禁记录即可，不要求计划单、故障单或作业记录。"""
    alignment = presence.align(package(compliance=EMPTY)["sources"], package(compliance=EMPTY))
    assert alignment.hint == presence.COMPLIANCE_HINT
    problem = review(alignment)
    assert problem and "线索前后 6 小时内有门禁记录或安防抓拍在场记录" in problem and "当日无同站工单" in problem
    for event_type, compliance in (("合规运维核查", "完全解释"), ("合规运维核查", "部分解释")):
        assert review(alignment, event_type=event_type, compliance=compliance) is None
    # 不得因无工单/无作业内容绕开定类与合规解释
    for event_type, compliance in (("疑似仪器故障", "部分解释"), ("疑似仪器故障", "完全解释"),
                                   ("合规运维核查", "不能解释"), ("合规运维核查", "无合规记录")):
        assert review(alignment, event_type=event_type, compliance=compliance)
    bad_note = "门禁2条仅为人员进出站房记录，当日同站无任何计划巡检/维护工单、无故障单，故在场与工单不能解释。"
    assert review(alignment, event_type="疑似仪器故障", compliance="不能解释", note=bad_note)
    assert review(alignment, event_type="疑似仪器故障", compliance="不能解释",
                  note="计划单处理中、未填执行内容，不能解释本次触发。")
    # 自由文本（包括看似具体的反证）不能绕过复核；必须提交结构化、可核对的当轮证据引用。
    assert review(alignment, event_type="疑似仪器故障", compliance="不能解释",
                  note="进站人员为保洁，巡检单针对上周任务，与本次触发无关。")
    from types import SimpleNamespace
    rebuttal = SimpleNamespace(category="non_maintenance", source="door", record_id="door-1",
                               start="2026-12-18 09:53:26", end="2026-12-18 09:53:26",
                               direction="当轮门禁记录显示为保洁人员，该记录不能支持运维到场解释。")
    row = {**DOOR["data"]["list"][0], "eventId": "door-1"}
    sources = {"door": {"status": "success", "data": {"list": [row]}}, "video": EMPTY, "compliance": EMPTY}
    verified_alignment = presence.align(sources, package(sources=sources))
    assert presence.validate_rebuttal(verified_alignment, rebuttal)
    assert review(verified_alignment, event_type="疑似仪器故障", compliance="不能解释",
                  rebuttals=[rebuttal]) is None
    assert not presence.validate_rebuttal(verified_alignment, SimpleNamespace(**{**rebuttal.__dict__, "record_id": "stale"}))
    pending = presence.review_problem(verified_alignment, event_type="数据异常待研判",
                                      compliance="不能解释", rebuttals=[])
    assert pending and "提交人工补证" in pending and "evidence_insufficient_reason" in pending


def test_captures_only_without_orders_still_points_to_compliance():
    """计划工单非必须：只有抓拍、没有门禁和工单时也先按合规运维核查核验。"""
    sources = package(door=EMPTY, compliance=EMPTY)["sources"]
    with_capture = presence.align(sources, package(door=EMPTY, compliance=EMPTY))
    assert with_capture.hint == presence.COMPLIANCE_HINT and not with_capture.doors_near
    # 触发后到场，即使未建故障单同样提示合规运维（工单常事后补录）
    after = package(door=EMPTY, compliance=FAULT_ORDER_AFTER_TRIGGER)
    alignment = presence.align(after["sources"], after)
    assert alignment.orders_after_trigger and alignment.hint == presence.COMPLIANCE_HINT
    assert alignment.relation(alignment.orders[0].created_at) == "触发后40分钟"


def test_captures_only_without_orders_still_compliance_and_interference_needs_evidence():
    bare = package(door=EMPTY, compliance=EMPTY)
    alignment = presence.align(bare["sources"], bare)
    assert alignment.hint == presence.COMPLIANCE_HINT
    problem = review(alignment)
    assert problem and "线索前后 6 小时内" in problem and "合规运维核查" in problem
    assert review(alignment, event_type="合规运维核查", compliance="部分解释") is None
    # 判人为干扰要写明画面/行为证据，且不能只拿无工单当理由
    assert review(alignment, event_type="疑似人员进入采样区干扰操作", compliance="无合规记录")
    assert review(alignment, event_type="疑似人员进入采样区干扰操作", compliance="无合规记录",
                  note="抓拍画面显示人员进入采样区接触采样口。")
    assert review(alignment, event_type="疑似仪器故障",
                  note="当日无工单、无作业记录。")
    assert review(alignment, event_type="疑似仪器故障",
                  note="抓拍为路过人员，未进站；数据无效标识与采样流量下降同窗。")


def test_presence_only_after_trigger_is_handling_and_still_compliance():
    """触发之后才出现的进站/抓拍是到场处置：按合规运维核查，不要求工单已建，不作异常成因。"""
    later_video = {"status": "success", "data": [
        {"alarm_id": 3, "captured_at": "2026-12-18 12:10:00", "event_type": "FaceStrange", "image_path": "backend/x/3.jpg"},
    ]}
    later_door = {"status": "success", "data": {"list": [
        {"personName": "王亚运", "eventTime": "2026-12-18T12:47:12", "eventName": "acs.acs.eventType.successCard"},
    ]}}
    for door, video in ((EMPTY, later_video), (later_door, later_video)):
        bare = package(door=door, video=video, compliance=EMPTY)
        alignment = presence.align(bare["sources"], bare)
        assert alignment.near and not alignment.before_trigger
        assert alignment.hint == presence.COMPLIANCE_HINT
        assert review(alignment) is not None
        assert review(alignment, event_type="合规运维核查", compliance="部分解释") is None
        # 触发后到场且建了针对该报警的工单，同样属于合规运维
        handling = package(door=door, video=video, compliance=FAULT_ORDER_AFTER_TRIGGER)
        assert presence.align(handling["sources"], handling).hint == presence.COMPLIANCE_HINT


def test_presence_between_first_clue_and_trigger_can_explain_the_trigger():
    """以触发告警为准：首条线索之后、触发之前进站，仍可能是触发告警的成因。"""
    between_door = {"status": "success", "data": {"list": [
        {"personName": "王亚运", "eventTime": "2026-12-18T10:30:00", "eventName": "acs.acs.eventType.successCard"},
    ]}}
    pkg = package("2026-12-18 10:00:00", "2026-12-18 11:00:00", door=between_door, video=EMPTY, compliance=EMPTY)
    alignment = presence.align(pkg["sources"], pkg)
    assert [item.at.strftime("%H:%M:%S") for item in alignment.before_trigger] == ["10:30:00"]
    assert not alignment.covers_window
    assert alignment.hint == presence.COMPLIANCE_HINT
    assert ("线索前后6小时内：门禁1条（触发前1；触发前最近 10:30:00 王亚运 刷卡，线索时段内，触发前30分钟）；无抓拍"
            in list(presence.alignment_lines(alignment)))


def test_presence_far_before_trigger_in_long_window_is_not_a_cause():
    """线索窗口拉得很长时也不外扩：离触发 6 小时以上的进站不解释本次触发，当日有计划单也一样。"""
    def door_at(hour):
        return {"status": "success", "data": {"list": [
            {"personName": "王亚运", "eventTime": f"2026-12-18T{hour}", "eventName": "acs.acs.eventType.successCard"},
        ]}}

    morning = package("2026-12-18 02:00:00", "2026-12-18 22:00:00", door=door_at("10:00:00"), video=EMPTY)
    alignment = presence.align(morning["sources"], morning)
    assert alignment.presence and not alignment.near
    assert alignment.plan_orders and alignment.hint is None
    assert review(alignment) is None
    assert ("线索前后6小时内无进站/抓拍记录（当日最近 10:00:00 王亚运 刷卡，线索时段内，触发前12小时）"
            in list(presence.alignment_lines(alignment)))
    # 首条线索前 6 小时内的进站可能是首条异常的成因，离触发再远也算
    dawn = package("2026-12-18 02:00:00", "2026-12-18 22:00:00", door=door_at("01:30:00"), video=EMPTY)
    early = presence.align(dawn["sources"], dawn)
    assert early.hint == presence.COMPLIANCE_HINT
    assert early.relation(early.before_trigger[0].at) == "首条线索前30分钟"
    assert ("线索前后6小时内：门禁1条（首条线索前1；触发前最近 01:30:00 王亚运 刷卡，首条线索前30分钟）；无抓拍"
            in list(presence.alignment_lines(early)))
    # 落在首末线索之间、但离触发 6 小时以内的进站才算临近
    evening = package("2026-12-18 02:00:00", "2026-12-18 22:00:00", door=door_at("20:00:00"), video=EMPTY)
    late = presence.align(evening["sources"], evening)
    assert len(late.before_trigger) == 1 and late.hint == presence.COMPLIANCE_HINT
    assert late.relation(late.before_trigger[0].at) == "线索时段内，触发前2小时"


def test_no_presence_nearby_gives_no_hint_even_with_plan_order():
    """以触发告警为准：在场离触发超过 6 小时，当日有计划单也不据此判合规（丹阳）。"""
    far = package("2026-12-17 22:00:00")
    alignment = presence.align(far["sources"], far)
    assert alignment is not None and not alignment.near and alignment.plan_orders
    assert alignment.hint is None
    assert review(alignment) is None
    # 当日根本没有进站和抓拍：只有计划单同样不下提示
    nobody = package(door=EMPTY, video=EMPTY)
    assert presence.align(nobody["sources"], nobody).hint is None
    # 没有线索时刻就无法对齐
    assert presence.align({}, {}) is None
    assert presence.review_problem(None, event_type="疑似仪器故障", compliance="不能解释", note=None) is None


def test_review_summary_carries_trigger_nearest_capture_and_order():
    alignment = presence.align(package()["sources"], package())
    problem = review(alignment)
    assert "在场与工单对齐" in problem and "onsite_om_note" in problem
    # 触发前后各几条写在最前：只有先于触发的抓拍才可能是成因
    assert ("抓拍2条（触发前1、后1；触发前最近 11:59:53 抓拍（有图），触发前7秒；"
            "触发后最近 12:29:09 抓拍，触发后29分钟）") in problem
    assert "季度巡检单（计划｜处理中｜运维填写｜隆力德） 触发前1小时36分创建，计划任务单" in problem
    problem = review(presence.align(package(door=EMPTY)["sources"], package(door=EMPTY)), note=None)
    assert "无门禁记录" in problem and "当日同站工单：10:23:57 季度巡检单（计划" in problem


def test_order_created_after_trigger_is_listed_with_its_object():
    sources = package("2026-12-17 22:00:00", door={"status": "success", "data": {"list": [
        {"personName": None, "eventTime": "2026-12-17T22:47:12", "eventName": "acs.acs.eventType.successCard"},
    ]}}, video={"status": "success", "data": [
        {"alarm_id": 700035, "captured_at": "2026-12-17 22:40:58", "event_type": "FaceStrange",
         "image_available": True, "image_path": "backend/x/700035.jpg"},
    ]}, compliance={"status": "success", "data": [
        {"workingOrderCode": "FA1", "orderTypeStr": "故障单", "orderCreateTypeStr": "计划外",
         "orderStatusStr": "处理中", "currentPointName": "故障处理", "createTime": "2026-12-17T23:01:48.58",
         "orderTitle": "12.17射阳监测站no流量报警", "deviceInfo": "NO2分析仪（TE-42i）", "operationUnitName": "江苏苏力"},
    ]})["sources"]
    alignment = presence.align(sources, package("2026-12-17 22:00:00"))
    assert alignment.hint == presence.COMPLIANCE_HINT and not alignment.covers_window
    order = alignment.orders[0]
    assert not order.planned and order.status == "处理中/故障处理"
    assert alignment.relation(order.created_at) == "触发后1小时1分"
    lines = list(presence.alignment_lines(alignment, "11:00 NO2 H；22:00 NO2 H"))
    assert lines[0].startswith("## 在场与工单对齐")
    assert lines[1] == "触发线索时刻 22:00:00；异常标记：11:00 NO2 H；22:00 NO2 H"
    assert "门禁 22:47:12 无姓名 刷卡（触发后47分钟）" in lines
    assert ("线索前后6小时内：门禁1条（触发后1；触发后最近 22:47:12 无姓名 刷卡，触发后47分钟）；"
            "抓拍1条（触发后1；触发后最近 22:40:58 抓拍（有图），触发后40分钟）") in lines
    assert ("当日同站工单1条：23:01:48 故障单（计划外｜处理中｜故障处理｜江苏苏力） 触发后1小时1分创建，"
            "12.17射阳监测站no流量报警｜NO2分析仪（TE-42i）") in lines


def test_alignment_lines_stay_silent_without_presence_or_orders():
    empty = {"time_windows": {"event": {"start": "2026-12-18 12:00:00", "end": "2026-12-18 12:00:00"}}, "sources": {}}
    assert list(presence.alignment_lines(presence.align(empty["sources"], empty))) == []
    assert list(presence.alignment_lines(None)) == []


def test_load_alignment_reads_external_source_files(tmp_path):
    """落盘证据包的来源明细在 sources/<来源名>.json，index.json 里只有元数据。"""
    full = package()
    index = tmp_path / "evidence" / "index.json"
    (index.parent / "sources").mkdir(parents=True)
    sources = full["sources"]
    index.write_text(json.dumps({
        "time_windows": full["time_windows"],
        "sources": {name: {key: value for key, value in source.items() if key != "data"}
                    for name, source in sources.items()},
    }, ensure_ascii=False), encoding="utf-8")
    for name, source in sources.items():
        (index.parent / "sources" / f"{name}.json").write_text(
            json.dumps({"data": source["data"], "event_id": "alarm:1", "source": name}, ensure_ascii=False),
            encoding="utf-8")
    alignment = presence.load_alignment(index)
    assert alignment.hint == presence.COMPLIANCE_HINT and len(alignment.orders) == 1


def test_parse_time_normalizes_fractions_and_zones():
    assert presence.parse_time("2026-12-17T23:01:48.58") == presence.parse_time("2026-12-17T23:01:48.580000")
    assert presence.parse_time("2026-12-17T16:00:00Z") == presence.parse_time("2026-12-18T00:00:00")
    assert presence.parse_time("2026-12-17 22:40:58") is not None
    assert presence.parse_time("") is None and presence.parse_time("not-a-time") is None
    assert presence.window_text(180) == "3小时" and presence.window_text(90) == "1小时30分" and presence.window_text(45) == "45分钟"
