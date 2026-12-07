from app.services.ops_audit.final_issue_list import build_final_issue_list
from app.services.ops_audit.rules import attachment_rules
from app.services.ops_audit.semantic import reviewer


def test_station_maintenance_candidate_prioritizes_matching_form_attachments():
    issues = []
    unrelated = [
        {
            "filename": f"流量检查照片-{index}.jpg",
            "typecode": "RF_Q_GaseousFlowCheck",
            "filepath": f"/WebFiles/NewFiles/Check/RF_Q_GaseousFlowCheck/{index}.jpg",
        }
        for index in range(25)
    ]
    station_maintain = [
        {
            "filename": "仪器显示数据及时间-1.jpg",
            "typecode": "RF_M_StationDeviceMaintain",
            "filepath": "/WebFiles/NewFiles/Check/RF_M_StationDeviceMaintain/1.jpg",
        },
        {
            "filename": "数采显示数据及时间.jpg",
            "typecode": "RF_M_StationDeviceMaintain",
            "filepath": "/WebFiles/NewFiles/Check/RF_M_StationDeviceMaintain/2.jpg",
        },
        {
            "filename": "空调滤网及仪器防尘网清洗.jpg",
            "typecode": "RF_M_StationDeviceMaintain",
            "filepath": "/WebFiles/NewFiles/Check/RF_M_StationDeviceMaintain/3.jpg",
        },
    ]

    attachment_rules.check_attachment_requirements(
        {
            "WORKINGORDERCODE": "CH2605191779157293812",
            "DDWORKINGORDERTYPE": "Check",
            "MAINTENANCETYPE": "Month",
        },
        [("RF_M_STATIONDEVICEMAINTAIN", {})],
        unrelated + station_maintain,
        [],
        issues,
    )

    matched = [issue for issue in issues if issue.rule_id == "ATTACHMENT_STATION_MAINTAIN_PHOTO_SEMANTIC_MISSING"]
    assert len(matched) == 1
    evidence = __import__("json").loads(matched[0].evidence)
    filenames = [item["name"] for item in evidence["sample_attachments"]]
    assert "仪器显示数据及时间-1.jpg" in filenames
    assert "数采显示数据及时间.jpg" in filenames
    assert "空调滤网及仪器防尘网清洗.jpg" in filenames
    assert "流量检查照片-0.jpg" not in filenames


def test_station_maintenance_photos_emit_semantic_candidate():
    issues = []
    attachment_rules.check_attachment_requirements(
        {
            "WORKINGORDERCODE": "CH2605151778803777982",
            "DDWORKINGORDERTYPE": "Check",
            "MAINTENANCETYPE": "Month",
        },
        [("RF_M_STATIONDEVICEMAINTAIN", {})],
        [
            {"filename": "时间一致性 (1).jpg"},
            {"filename": "检查颗粒物 (1).jpg"},
            {"filename": "过滤网清洗.jpg"},
        ],
        [],
        issues,
    )

    matched = [issue for issue in issues if issue.rule_id == "ATTACHMENT_STATION_MAINTAIN_PHOTO_SEMANTIC_MISSING"]
    assert len(matched) == 1
    assert "文件名语义判断" in matched[0].message


def test_station_maintenance_photos_emit_candidate_for_mobile_or_not_applicable_maintenance():
    issues = []
    attachment_rules.check_attachment_requirements(
        {
            "WORKINGORDERCODE": "WO-MOBILE-STATION",
            "DDWORKINGORDERTYPE": "Check",
            "MAINTENANCETYPE": "Month",
        },
        [
            (
                "RF_M_STATIONDEVICEMAINTAIN",
                {
                    "WORKINGORDERCODE": "WO-MOBILE-STATION",
                    "REMARK": "本工单为流动监测车月度开机维护记录，跟常规站点月度工单维护内容不完全一样，过滤网清洗无需每月执行。",
                },
            )
        ],
        [],
        [],
        issues,
    )

    assert any(issue.rule_id == "ATTACHMENT_STATION_MAINTAIN_PHOTO_SEMANTIC_MISSING" for issue in issues)


def test_station_maintenance_filename_batch_clears_covered_photos(monkeypatch):
    captured_payload = {}

    def fake_llm(_prompt, payload, **_kwargs):
        captured_payload.update(__import__("json").loads(payload))
        return {
            "results": [
                {
                    "working_order_code": "WO-A",
                    "covered_types": {
                        "particle_clock_photo": ["检查颗粒物 (1).jpg"],
                        "data_logger_clock_photo": ["时间一致性 (1).jpg"],
                        "filter_cleaning_photo": ["过滤网清洗.jpg"],
                    },
                    "missing_types": [],
                    "uncertain_types": [],
                    "evidence": [],
                    "confidence": 0.9,
                }
            ]
        }

    monkeypatch.setattr(
        reviewer,
        "_call_semantic_llm_json",
        fake_llm,
    )

    results = reviewer.build_semantic_review_results(_audit_with_attachment_candidate("WO-A"), {})

    assert results["results"][0]["judgment"] == "cleared"
    assert results["results"][0]["can_promote_to_final_issue"] is False
    assert captured_payload["items"][0]["type_definitions"]["particle_clock_photo"]


def test_station_maintenance_filename_batch_sends_rf_remarks_and_clears_exemptions(monkeypatch):
    captured_payload = {}

    def fake_llm(_prompt, payload, **_kwargs):
        captured_payload.update(__import__("json").loads(payload))
        return {
            "results": [
                {
                    "working_order_code": "WO-EXEMPT",
                    "is_exempt": True,
                    "exemption_reason": "RF备注说明为流动监测车，过滤网清洗无需每月执行。",
                    "covered_types": {},
                    "missing_types": ["particle_clock_photo", "data_logger_clock_photo", "filter_cleaning_photo"],
                    "uncertain_types": [],
                    "evidence": [],
                    "confidence": 0.88,
                }
            ]
        }

    monkeypatch.setattr(reviewer, "_call_semantic_llm_json", fake_llm)

    results = reviewer.build_semantic_review_results(
        _audit_with_attachment_candidate("WO-EXEMPT"),
        {
            "rf_forms": {
                "RF_M_STATIONDEVICEMAINTAIN": [
                    {
                        "WORKINGORDERCODE": "WO-EXEMPT",
                        "REMARK": "本工单为流动监测车月度开机维护记录，跟常规站点月度工单维护内容不完全一样，过滤网清洗无需每月执行。",
                    }
                ]
            }
        },
    )

    item = captured_payload["items"][0]
    assert "流动监测车" in item["rf_remarks"]
    assert item["exemption_review_required"] is True
    assert results["results"][0]["judgment"] == "cleared"
    assert results["results"][0]["can_promote_to_final_issue"] is False


def test_station_maintenance_filename_batch_confirms_missing_photos(monkeypatch):
    monkeypatch.setattr(
        reviewer,
        "_call_semantic_llm_json",
        lambda *args, **kwargs: {
            "results": [
                {
                    "working_order_code": "WO-B",
                    "covered_types": {"filter_cleaning_photo": ["过滤网清洗.jpg"]},
                    "missing_types": ["particle_clock_photo", "data_logger_clock_photo"],
                    "uncertain_types": [],
                    "evidence": [],
                    "confidence": 0.91,
                }
            ]
        },
    )

    audit = _audit_with_attachment_candidate(
        "WO-B",
        [
            {"name": "检查颗粒物 (1).jpg"},
            {"name": "滤网清洗.jpg"},
            {"name": "总管温控显示.jpg"},
        ],
    )
    results = reviewer.build_semantic_review_results(audit, {})

    assert results["results"][0]["judgment"] == "confirmed_issue"
    assert results["results"][0]["supported_rule_ids"] == ["ATTACHMENT_STATION_MAINTAIN_PHOTO_SEMANTIC_MISSING"]
    # "检查颗粒物 (1).jpg" 按类型定义覆盖 particle_clock_photo，只剩数采时钟缺失。
    assert "data_logger_clock_photo" in results["results"][0]["conclusion"]
    assert "particle_clock_photo" not in results["results"][0]["conclusion"]

    final_list = build_final_issue_list(audit, results)
    promoted = [
        item
        for item in final_list["items"]
        if item["rule_id"] == "ATTACHMENT_STATION_MAINTAIN_PHOTO_SEMANTIC_MISSING"
    ]
    assert len(promoted) == 1
    assert promoted[0]["source"] == "semantic_review"
    assert promoted[0]["rf_form_name"] == "站点设备维护现场照片"
    assert "data_logger_clock_photo" in (promoted[0].get("semantic_conclusion") or "")


def _audit_with_attachment_candidate(code: str, sample_attachments: list | None = None) -> dict:
    evidence = {
        "working_order_code": code,
        "requirement_id": "MONTH_STATION_MAINTAIN_PHOTOS",
        "requirement_name": "站点设备维护现场照片",
        "required_types": ["particle_clock_photo", "data_logger_clock_photo", "filter_cleaning_photo"],
        "sample_attachments": sample_attachments
        or [
            {"name": "时间一致性 (1).jpg"},
            {"name": "检查颗粒物 (1).jpg"},
            {"name": "过滤网清洗.jpg"},
        ],
    }
    issue = {
        "rule_id": "ATTACHMENT_STATION_MAINTAIN_PHOTO_SEMANTIC_MISSING",
        "severity": "中",
        "assessment": "candidate_issue",
        "field": "attachment.MONTH_STATION_MAINTAIN_PHOTOS.filename_semantics",
        "message": "站点设备维护现场照片需通过文件名语义判断是否覆盖必需照片类型",
        "evidence": __import__("json").dumps(evidence, ensure_ascii=False),
    }
    return {
        "records": [
            {
                "working_order_code": code,
                "station_id": "1",
                "order_type": "Check",
                "maintenance_type": "Month",
                "finish_time": "2026-05-27 10:00:00",
                "audit_level": "需语义复核",
                "score": 80,
                "attachment_count": 3,
                "workflow_steps": [],
                "rf_tables": ["RF_M_STATIONDEVICEMAINTAIN"],
                "scoring_issues": [issue],
            }
        ]
    }


def _photo_task(audit: dict, code: str) -> dict:
    return {
        "working_order_code": code,
        "semantic_focus": ["ATTACHMENT_STATION_MAINTAIN_PHOTO_SEMANTIC_MISSING"],
        "evidence_summary": {"sample_issues": audit["records"][0]["scoring_issues"]},
    }


def test_particle_clock_photo_accepts_pm_instrument_check_filenames(monkeypatch):
    # 2026-11-30 黄埔港/天河五山：类型定义包含"监测仪器/显示数据/仪器检查相关
    # 现场照片"，PM10/PM2.5 气密性/参数/流量等文件名应按颗粒物仪器照片处理。
    monkeypatch.setattr(
        reviewer,
        "_call_semantic_llm_json",
        lambda *args, **kwargs: {
            "results": [
                {
                    "working_order_code": "WO-C",
                    "is_exempt": False,
                    "covered_types": {
                        "data_logger_clock_photo": ["时间一致性 (1).jpg"],
                        "filter_cleaning_photo": ["过滤网清洗.jpg"],
                    },
                    "missing_types": ["particle_clock_photo"],
                    "uncertain_types": [],
                    "confidence": 0.9,
                }
            ]
        },
    )

    audit = _audit_with_attachment_candidate("WO-C")
    result = reviewer._review_filename_attachment_tasks_batch(
        [_photo_task(audit, "WO-C")], {}, {}, {}, {}
    )["WO-C"]

    assert result["judgment"] == "cleared"
    assert result["can_promote_to_final_issue"] is False


def test_data_logger_clock_photo_still_missing_without_datalogger_filename(monkeypatch):
    # 南城元美/东莞麻涌：只有"仪器时钟校对"，没有数采/数据采集/一致性类文件名，
    # data_logger_clock_photo 仍应判缺失，不能被颗粒物照片兜底覆盖。
    monkeypatch.setattr(
        reviewer,
        "_call_semantic_llm_json",
        lambda *args, **kwargs: {
            "results": [
                {
                    "working_order_code": "WO-D",
                    "is_exempt": False,
                    "covered_types": {
                        "particle_clock_photo": ["仪器时钟校对.jpg"],
                        "filter_cleaning_photo": ["仪器散热滤网和空调滤网清洗.jpg"],
                    },
                    "missing_types": ["data_logger_clock_photo"],
                    "uncertain_types": [],
                    "confidence": 0.9,
                }
            ]
        },
    )

    audit = _audit_with_attachment_candidate("WO-D")
    evidence = __import__("json").loads(audit["records"][0]["scoring_issues"][0]["evidence"])
    evidence["sample_attachments"] = [
        {"name": "仪器时钟校对.jpg"},
        {"name": "仪器散热滤网和空调滤网清洗.jpg"},
        {"name": "PM10气密性检查.jpg"},
    ]
    audit["records"][0]["scoring_issues"][0]["evidence"] = __import__("json").dumps(
        evidence, ensure_ascii=False
    )
    result = reviewer._review_filename_attachment_tasks_batch(
        [_photo_task(audit, "WO-D")], {}, {}, {}, {}
    )["WO-D"]

    assert result["judgment"] == "confirmed_issue"
    assert "data_logger_clock_photo" in result["conclusion"]


def test_data_logger_clock_photo_accepts_time_consistency_filename(monkeypatch):
    # 2026-11-18 博罗罗阳："颗粒物时间一致性检查.jpg" 同时含颗粒物与时间一致性，
    # 类型定义中 data_logger_clock_photo 明确包含"时间一致性"，应覆盖数采时钟。
    monkeypatch.setattr(
        reviewer,
        "_call_semantic_llm_json",
        lambda *args, **kwargs: {
            "results": [
                {
                    "working_order_code": "WO-E",
                    "is_exempt": False,
                    "covered_types": {
                        "particle_clock_photo": ["颗粒物时间一致性检查.jpg"],
                        "filter_cleaning_photo": ["清洁空调分析仪滤网.jpg"],
                    },
                    "missing_types": ["data_logger_clock_photo"],
                    "uncertain_types": [],
                    "confidence": 0.95,
                }
            ]
        },
    )

    audit = _audit_with_attachment_candidate("WO-E")
    evidence = __import__("json").loads(audit["records"][0]["scoring_issues"][0]["evidence"])
    evidence["sample_attachments"] = [
        {"name": "颗粒物时间一致性检查.jpg"},
        {"name": "清洁空调分析仪滤网.jpg"},
        {"name": "总管温控显示.jpg"},
        {"name": "pm10流量检漏.jpg"},
        {"name": "pm2.5流量检漏.jpg"},
    ]
    audit["records"][0]["scoring_issues"][0]["evidence"] = __import__("json").dumps(
        evidence, ensure_ascii=False
    )
    result = reviewer._review_filename_attachment_tasks_batch(
        [_photo_task(audit, "WO-E")], {}, {}, {}, {}
    )["WO-E"]

    assert result["judgment"] == "cleared"
    assert result["can_promote_to_final_issue"] is False


def test_station_maintenance_pdf_text_covers_clock_and_filter_exemption(monkeypatch):
    # 2026-11-28 流动监测车1：唯一附件是《粤ABK983 11月任务.pdf》，文件名
    # 看不出内容，但 PDF 文本层明确有"仪器时钟及数采仪时钟检查"和
    # "滤网保存干净完好无需每个月清理"。应据此清除误报。
    captured_payload = {}

    def fake_llm(_prompt, payload, **_kwargs):
        captured_payload.update(__import__("json").loads(payload))
        return {
            "results": [
                {
                    "working_order_code": "WO-PDF",
                    "is_exempt": False,
                    "covered_types": {},
                    "missing_types": [
                        "particle_clock_photo",
                        "data_logger_clock_photo",
                        "filter_cleaning_photo",
                    ],
                    "uncertain_types": [],
                    "evidence": [],
                    "confidence": 0.9,
                }
            ]
        }

    monkeypatch.setattr(reviewer, "_call_semantic_llm_json", fake_llm)
    monkeypatch.setattr(
        reviewer,
        "extract_pdf_text_excerpts",
        lambda *args, **kwargs: [
            {
                "filename": "粤ABK983 11月任务.pdf",
                "filepath": "/WebFiles/2026/11/28/Check/RF_M_StationDeviceMaintain/x.pdf",
                "status": "success",
                "page_count": 13,
                "text": (
                    "监测车1（粤ABK983）本月无出车任务，由于设备常年停机不运行空调及"
                    "仪器滤网保存干净完好无需每个月清理。\n"
                    "仪器时钟及数采仪时钟检查：\n"
                    "清洁切割器："
                ),
            }
        ],
    )

    audit = _audit_with_attachment_candidate(
        "WO-PDF",
        [
            {
                "name": "粤ABK983 11月任务.pdf",
                "filepath": "/WebFiles/2026/11/28/Check/RF_M_StationDeviceMaintain/x.pdf",
            }
        ],
    )
    result = reviewer._review_filename_attachment_tasks_batch(
        [_photo_task(audit, "WO-PDF")], {}, {}, {}, {}
    )["WO-PDF"]

    assert result["judgment"] == "cleared"
    assert result["can_promote_to_final_issue"] is False
    item = captured_payload["items"][0]
    assert item["attachment_texts"][0]["filename"] == "粤ABK983 11月任务.pdf"
    assert "仪器时钟及数采仪时钟检查" in item["attachment_texts"][0]["text"]

    final_list = build_final_issue_list(
        audit, {"results": [result]}
    )
    assert not [
        entry
        for entry in final_list["items"]
        if entry["rule_id"] == "ATTACHMENT_STATION_MAINTAIN_PHOTO_SEMANTIC_MISSING"
    ]


def test_station_maintenance_pdf_text_without_clock_title_keeps_clock_missing(monkeypatch):
    # 文本层只有"清洁切割器"，不能据此推断时钟照片已覆盖；时钟缺失仍应上报。
    monkeypatch.setattr(
        reviewer,
        "_call_semantic_llm_json",
        lambda *args, **kwargs: {
            "results": [
                {
                    "working_order_code": "WO-PDF-NO-CLOCK",
                    "is_exempt": False,
                    "covered_types": {"filter_cleaning_photo": ["过滤网清洗.jpg"]},
                    "missing_types": ["particle_clock_photo", "data_logger_clock_photo"],
                    "uncertain_types": [],
                    "confidence": 0.9,
                }
            ]
        },
    )
    monkeypatch.setattr(
        reviewer,
        "extract_pdf_text_excerpts",
        lambda *args, **kwargs: [
            {
                "filename": "监测车月任务.pdf",
                "status": "success",
                "text": "清洁切割器：",
            }
        ],
    )

    audit = _audit_with_attachment_candidate(
        "WO-PDF-NO-CLOCK",
        [{"name": "监测车月任务.pdf", "filepath": "/WebFiles/x.pdf"}],
    )
    result = reviewer._review_filename_attachment_tasks_batch(
        [_photo_task(audit, "WO-PDF-NO-CLOCK")], {}, {}, {}, {}
    )["WO-PDF-NO-CLOCK"]

    assert result["judgment"] == "confirmed_issue"
    assert "particle_clock_photo" in result["conclusion"]
    assert "data_logger_clock_photo" in result["conclusion"]


def test_station_maintenance_pdf_text_filter_exemption_keeps_clock_missing(monkeypatch):
    # 文本层只说明滤网无需每月清洗，没有时钟检查标题：只豁免滤网类型，
    # 时钟缺失仍应上报，不能把整单标成已豁免。
    monkeypatch.setattr(
        reviewer,
        "_call_semantic_llm_json",
        lambda *args, **kwargs: {
            "results": [
                {
                    "working_order_code": "WO-PDF-FILTER-ONLY",
                    "is_exempt": False,
                    "covered_types": {},
                    "missing_types": [
                        "particle_clock_photo",
                        "data_logger_clock_photo",
                        "filter_cleaning_photo",
                    ],
                    "uncertain_types": [],
                    "confidence": 0.9,
                }
            ]
        },
    )
    monkeypatch.setattr(
        reviewer,
        "extract_pdf_text_excerpts",
        lambda *args, **kwargs: [
            {
                "filename": "监测车月任务.pdf",
                "status": "success",
                "text": "由于设备常年停机，仪器滤网保存干净完好无需每个月清理。",
            }
        ],
    )

    audit = _audit_with_attachment_candidate(
        "WO-PDF-FILTER-ONLY",
        [{"name": "监测车月任务.pdf", "filepath": "/WebFiles/x.pdf"}],
    )
    result = reviewer._review_filename_attachment_tasks_batch(
        [_photo_task(audit, "WO-PDF-FILTER-ONLY")], {}, {}, {}, {}
    )["WO-PDF-FILTER-ONLY"]

    assert result["judgment"] == "confirmed_issue"
    assert "particle_clock_photo" in result["conclusion"]
    assert "data_logger_clock_photo" in result["conclusion"]
    assert "filter_cleaning_photo" not in result["conclusion"]


def test_data_logger_clock_photo_accepts_data_acquisition_pc_filename(monkeypatch):
    # 2026-12-07 吴川振文/吴川梅岭：站房数采运行在数据采集工控机上，现场照片
    # 常直接命名为"工控机.jpg"，照片内容即数采系统屏幕（含系统日期时间）。
    # 文件名语义复核不能把该照片判成数采时钟缺失。
    monkeypatch.setattr(
        reviewer,
        "_call_semantic_llm_json",
        lambda *args, **kwargs: {
            "results": [
                {
                    "working_order_code": "WO-PC",
                    "is_exempt": False,
                    "covered_types": {
                        "particle_clock_photo": ["PM10检查.jpg"],
                        "filter_cleaning_photo": ["空调滤网.jpg", "防尘网.jpg"],
                    },
                    "missing_types": ["data_logger_clock_photo"],
                    "uncertain_types": [],
                    "confidence": 0.75,
                }
            ]
        },
    )

    audit = _audit_with_attachment_candidate("WO-PC")
    evidence = __import__("json").loads(audit["records"][0]["scoring_issues"][0]["evidence"])
    evidence["sample_attachments"] = [
        {"name": "工控机.jpg"},
        {"name": "PM10检查.jpg"},
        {"name": "空调滤网.jpg"},
        {"name": "防尘网.jpg"},
    ]
    audit["records"][0]["scoring_issues"][0]["evidence"] = __import__("json").dumps(
        evidence, ensure_ascii=False
    )
    result = reviewer._review_filename_attachment_tasks_batch(
        [_photo_task(audit, "WO-PC")], {}, {}, {}, {}
    )["WO-PC"]

    assert "工控机" in reviewer.STATION_MAINTAIN_TYPE_DEFINITIONS["data_logger_clock_photo"]
    assert result["judgment"] == "cleared"
    assert result["can_promote_to_final_issue"] is False
