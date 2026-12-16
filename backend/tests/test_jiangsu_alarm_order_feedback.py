"""江苏平台告警工单详单解析测试：字段口径取自平台 AlarmStepList.vue。"""
from __future__ import annotations

import asyncio

import pytest

from app.tools.jiangsu.alarm_order_feedback import summarize_alarm_order_feedback
from app.tools.jiangsu import platform_workflow as module


def test_summarize_instrument_fault_feedback_reads_steps_and_file_names_only():
    detail = {
        "wo": {"workingOrderCode": "AL2601", "orderType": "InstrumentFault", "orderStatus": "Finish"},
        "details": [],
        "workFlowInfo": {"stepList": [
            {"guid": "create", "formCode": "CreateOrder", "taskName": "创建工单",
             "orderDetailDto": {"isSubmit": True, "submitRemark": "不应出现"},
             "commonFile": [{"fileName": "创建草稿附件.jpg"}]},
            {"guid": "process", "formCode": "InstrumentFaultProcess", "taskName": "故障处理",
             "orderDetailDto": {
                 "isSubmit": True, "isHistory": True,
                 "processUserName": "张三", "processTimeStr": "2026-12-05 10:00:00",
                 "alarmJudgments": [
                     {"alarmKey": "a1", "sequence": 1, "isJudgmentNormal": False, "isAffectData": "true"},
                 ],
                 "isUnplannedEntry": True,
                 "alarmHandlingMethod": "现场维修",
                 "submitRemark": "更换采样泵并复测",
                 "isRecommendDeleteData": True,
                 "suggestedDeleteData": [
                     {"factor": "PM2.5", "date": "2026-12-05", "startTime": 1, "endTime": 3},
                 ],
             },
             "commonFile": [
                 {"fileName": "现场照片.jpg", "filePath": "/secret/path/现场照片.jpg"},
                 {"FILENAME": "维修单.pdf", "FILEPATH": "/secret/维修单.pdf"},
             ]},
            {"guid": "review", "formCode": "InstrumentFaultCenterApprove", "taskName": "省中心审核",
             "orderDetailDto": {
                 "isSubmit": True, "processStatus": True, "submitRemark": "同意归档",
                 "processUserName": "李四", "processTimeStr": "2026-12-05 11:00:00",
             }},
            {"guid": "pending", "formCode": "InstrumentFaultProcess", "taskName": "待处理节点",
             "orderDetailDto": {"isSubmit": False, "isHistory": False, "processStatus": True},
             "commonFile": [{"fileName": "未提交附件.jpg"}]}, 
        ]},
    }
    result = summarize_alarm_order_feedback(detail)
    text = result["feedback"]
    assert "故障处理（张三，2026-12-05 10:00:00）" in text
    assert "1. 报警研判是否正常：否；是否影响数据：是" in text
    assert "是否计划外进站：是" in text
    assert "处理方式：现场维修" in text
    assert "处理说明：更换采样泵并复测" in text
    assert "是否建议数据剔除：是" in text
    assert "建议剔除数据：PM2.5 2026-12-05 1~3时" in text
    assert "省中心审核（李四，2026-12-05 11:00:00）" in text
    assert "是否通过：是" in text
    assert "审核说明：同意归档" in text
    assert "不应出现" not in text
    assert "待处理节点" not in text
    assert "/secret/" not in text
    assert result["attachments"] == ["现场照片.jpg", "维修单.pdf"]


def test_summarize_feedback_filters_pending_attachments_and_strips_paths():
    detail = {"wo": {"orderType": "InstrumentFault"}, "workFlowInfo": {"stepList": [
        {"formCode": "CreateOrder", "commonFile": ["C:\\private\\draft.jpg"]},
        {"formCode": "InstrumentFaultProcess", "orderDetailDto": {"isSubmit": False},
         "commonFile": [{"fileName": "https://files.invalid/private/pending.png?token=secret"}]},
        {"formCode": "InstrumentFaultProcess", "orderDetailDto": {"isSubmit": True},
         "commonFile": ["C:\\private\\final.jpg", {"fileName": "/private/final.jpg"}]},
    ]}}
    result = summarize_alarm_order_feedback(detail)
    assert result["attachments"] == ["final.jpg"]
    assert "private" not in " ".join(result["attachments"])


def test_summarize_person_intrusion_and_fog_cannon_feedback_fields():
    person = {
        "wo": {"orderType": "PersonIntrusion"},
        "workFlowInfo": {"stepList": [
            {"formCode": "PersonIntrusionProcess", "taskName": "现场处理",
             "orderDetailDto": {
                 "isSubmit": True,
                 "alarmJudgments": [
                     {"sequence": 1, "isStranger": False, "entryPersonType": "运维人员"},
                 ],
                 "isUnplannedEntry": True, "entryVoucherOrderCode": "MTC202612050001",
                 "submitRemark": "已核验凭证",
             },
             "commonFile": [{"fileName": "进站凭证.png"}]},
            {"formCode": "PersonIntrusionVideoReview", "taskName": "视频审核",
             "orderDetailDto": {"isSubmit": True, "processStatus": True,
                                "needInterferenceReview": True, "submitRemark": "视频确认进站"}},
            {"formCode": "PersonIntrusionInterferenceReview", "taskName": "干扰审核",
             "orderDetailDto": {"isSubmit": True, "processRemark1": "true",
                                "submitRemark": "影像识别为人员靠近采样口"}},
            {"formCode": "PersonIntrusionArchive", "taskName": "报警归档",
             "orderDetailDto": {"isSubmit": True, "processRemark1": "严重", "processRemark2": "高"}},
        ]},
    }
    text = summarize_alarm_order_feedback(person)["feedback"]
    assert "1. 是否为陌生人：否；进站人员类型：运维人员" in text
    assert "是否计划外进站：是" in text
    assert "进站凭证（工单号）：MTC202612050001" in text
    assert "备注：已核验凭证" in text
    assert "视频审核" in text and "是否合格：是" in text and "是否需要人为干扰组协审：是" in text
    assert "是否涉及人为干扰：是" in text and "审核意见：影像识别为人员靠近采样口" in text
    assert "人为干扰风险：严重" in text and "工单质量：高" in text

    fog = {
        "wo": {"orderType": "FogCannon"},
        "workFlowInfo": {"stepList": [
            {"formCode": "FogCannonProcess", "taskName": "现场处理",
             "orderDetailDto": {
                 "isSubmit": True,
                 "alarmJudgments": [
                     {"sequence": 1, "isAlarmInfoCorrect": True, "isSprayedSamplingArea": False},
                 ],
                 "isUnplannedEntry": False,
             },
             "commonFile": [{"fileName": "现场照片.png"}]},
            {"formCode": "FogCannonArchive", "taskName": "报警归档",
             "orderDetailDto": {"isSubmit": True, "processRemark1": "一般", "processRemark2": "中"}},
        ]},
    }
    fog_result = summarize_alarm_order_feedback(fog)
    assert "1. 报警信息是否正确：是；是否喷到采样区域/是否触碰采样设备：否" in fog_result["feedback"]
    assert "是否计划外进站：否" in fog_result["feedback"]
    assert "人为干扰风险：一般" in fog_result["feedback"]
    assert fog_result["attachments"] == ["现场照片.png"]


def test_summarize_empty_detail_returns_no_feedback():
    assert summarize_alarm_order_feedback({}) == {"feedback": "", "attachments": []}


def test_fetch_alarm_order_detail_uses_alarm_order_endpoint_and_validates_code():
    class FakeApi:
        def __init__(self, result):
            self.result = result
            self.gets = []

        async def get(self, path, params):
            self.gets.append((path, list(params)))
            return self.result

    detail = {"wo": {"workingOrderCode": "AL2601", "orderType": "InstrumentFault"},
              "workFlowInfo": {"stepList": []}}
    api = FakeApi({"result": detail})
    result = asyncio.run(module.fetch_alarm_order_detail("AL2601", api=api))
    assert result == detail
    assert api.gets == [(module._ALARM_ORDER_DETAIL_PATH, [("workingOrderCode", "AL2601")])]

    mismatch = FakeApi({"result": {"wo": {"workingOrderCode": "AL9999"}}})
    with pytest.raises(ValueError, match="编号不匹配"):
        asyncio.run(module.fetch_alarm_order_detail("AL2601", api=mismatch))

    missing = FakeApi({"result": None})
    with pytest.raises(ValueError, match="未返回工单"):
        asyncio.run(module.fetch_alarm_order_detail("AL2601", api=missing))
    missing_code = FakeApi({"result": {"wo": {"orderType": "InstrumentFault"}}})
    with pytest.raises(ValueError, match="缺少工单编号"):
        asyncio.run(module.fetch_alarm_order_detail("AL2601", api=missing_code))
