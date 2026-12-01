"""附件双表镜像去重回归（2026-11-30）。

广东源库 wo_commonfile_links（attachments）与 WO_COMMONFILE（wo_commonfile）是同一批
文件的两份镜像行；引擎与证据层此前按工单直接拼接，导致附件计数与证据清单翻倍
（徐闻海安"现有附件 4 个"实为 2 张照片，西园路 item_match 证据 2 个文件列 4 次）。
"""

from app.services.ops_audit.attachment_sources import (
    attachment_source_key,
    drop_mirrored_attachments,
    merge_attachment_records,
)
from app.services.ops_audit.evidence_builder import (
    build_structured_detail_evidence,
    build_summary_evidence,
)
from app.services.ops_work_order_audit_engine import audit_dataset

CODE = "CH2611131794558038220"


def _link(name, typecode, path, code=CODE):
    return {
        "ID": abs(hash(path)) % 100000,
        "REFID": code,
        "FUNCTIONCODE": "SupCheck",
        "TYPECODE": typecode,
        "FILENAME": name,
        "FILEPATH": path,
    }


def _mirror(name, typecode, path, code=CODE):
    record = _link(name, typecode, path, code)
    record["WCFID"] = record.pop("ID")
    return record


def _pair(name, typecode, path, code=CODE):
    return _link(name, typecode, path, code), _mirror(name, typecode, path, code)


def _mirrored_dataset():
    links = []
    mirrors = []
    for name, typecode, path in (
        ("显示流量.jpg", "Sup_RF_DeviceFlowCheck_NH3", "/WebFiles/NewFiles/2026/11/13/SupCheck/A/1.jpg"),
        ("测量流量.jpg", "Sup_RF_DeviceFlowCheck_NH3", "/WebFiles/NewFiles/2026/11/13/SupCheck/A/2.jpg"),
    ):
        link, mirror = _pair(name, typecode, path)
        links.append(link)
        mirrors.append(mirror)
    return {
        "orders": [
            {
                "WORKINGORDERCODE": CODE,
                "STATIONID": "30",
                "DDWORKINGORDERTYPE": "SupCheck",
                "MAINTENANCETYPE": "Month",
                "CREATETIME": "2026-11-13 16:20:38",
                "DDWORKINGORDERSTATUS": "Finish",
            }
        ],
        "details": [],
        "stations": [],
        "devices": [],
        "rf_forms": {},
        "attachments": links,
        "wo_commonfile": mirrors,
    }


def test_attachment_source_key_matches_mirrored_rows():
    link, mirror = _pair(
        "显示流量.jpg",
        "Sup_RF_DeviceFlowCheck_NH3",
        "/WebFiles/NewFiles/2026/11/13/SupCheck/A/1.jpg",
    )
    assert attachment_source_key(link) == attachment_source_key(mirror)
    assert attachment_source_key(link) == (
        "sup_rf_deviceflowcheck_nh3",
        "/webfiles/newfiles/2026/11/13/supcheck/a/1.jpg",
    )


def test_attachment_source_key_normalizes_path_prefix():
    link = _link("a.jpg", "T", "/WebFiles/NewFiles/x/1.jpg")
    url_mirror = _mirror("a.jpg", "T", "http://172.20.105.179:8080/WebFiles/NewFiles/x/1.jpg")
    assert attachment_source_key(link) == attachment_source_key(url_mirror)


def test_drop_mirrored_attachments_keeps_only_wo_only_rows():
    _, mirror_a = _pair("a.jpg", "T", "/WebFiles/x/a.jpg")
    _, mirror_b = _pair("b.jpg", "T", "/WebFiles/x/b.jpg")
    primary = {"CH": [_link("a.jpg", "T", "/WebFiles/x/a.jpg")]}
    kept = drop_mirrored_attachments(primary, {"CH": [mirror_a, mirror_b]})

    assert [record["FILENAME"] for record in kept["CH"]] == ["b.jpg"]


def test_drop_mirrored_attachments_ignores_other_orders():
    primary = {"CH_A": [_link("a.jpg", "T", "/WebFiles/x/a.jpg", code="CH_A")]}
    other = {"CH_B": [_mirror("a.jpg", "T", "/WebFiles/x/a.jpg", code="CH_B")]}
    kept = drop_mirrored_attachments(primary, other)

    assert len(kept["CH_B"]) == 1


def test_merge_attachment_records_dedupes_mirrored_rows():
    link, mirror = _pair("a.jpg", "T", "/WebFiles/x/a.jpg")
    extra = _mirror("b.jpg", "T", "/WebFiles/x/b.jpg")
    merged = merge_attachment_records([link], [mirror, extra])

    assert [record["FILENAME"] for record in merged] == ["a.jpg", "b.jpg"]


def test_merge_attachment_records_keeps_same_file_under_different_typecodes():
    link = _link("证书.pdf", "Sup_RF_DeviceFlowCheck_NH3", "/WebFiles/x/c.pdf")
    other_type = _mirror("证书.pdf", "Sup_RF_DeviceFlowCheck_PM1", "/WebFiles/x/c.pdf")
    merged = merge_attachment_records([link], [other_type])

    assert len(merged) == 2


def test_summary_evidence_counts_mirrored_attachments_once():
    evidence = build_summary_evidence(_mirrored_dataset())

    assert evidence["records"][0]["attachment_count"] == 2


def test_structured_detail_evidence_counts_mirrored_attachments_once():
    evidence = build_structured_detail_evidence(_mirrored_dataset(), working_order_code=CODE)

    inventory = evidence["records"][0]["attachment_inventory"]
    assert inventory["attachment_count"] == 2
    assert len(inventory["items"]) == 2


def test_audit_dataset_counts_mirrored_attachments_once():
    audit = audit_dataset(_mirrored_dataset(), enable_visual=False)

    assert audit["records"][0]["attachment_count"] == 2


def test_audit_dataset_still_sees_mirrored_stale_data_file():
    """去重只剔除镜像行、不丢文件：质控数据文件在 links 与 WO_COMMONFILE 各一份时，
    周期及时性仍能按文件名日期判过期（2026-11-02 紫马岭/市生态环境局回放回归）。"""

    filename = "广东省中山市紫马岭公园站NMHC监测仪2026.10.12零气空白等质控数据.xlsx"
    path = "/WebFiles/NewFiles/2026/10/25/SupCheck/Sup_RF_Week_NMHCQC_NMHC/1.xlsx"
    dataset = {
        "orders": [
            {
                "WORKINGORDERCODE": CODE,
                "STATIONID": "30",
                "DDWORKINGORDERTYPE": "SupCheck",
                "MAINTENANCETYPE": "Week",
                "CREATETIME": "2026-10-25 10:00:00",
                "DDWORKINGORDERSTATUS": "Finish",
            }
        ],
        "details": [],
        "stations": [],
        "devices": [],
        "rf_forms": {
            "SUP_RF_COMMON": [
                {
                    "WORKINGORDERCODE": CODE,
                    "STATIONID": "30",
                    "RULEITEMTAG": "Sup_RF_Week_NMHCQC",
                    "POLLUTANTTYPE": "NMHC",
                    "CHECKDATE": "2026-10-20 00:00:00",
                }
            ]
        },
        "attachments": [_link(filename, "Sup_RF_Week_NMHCQC_NMHC", path)],
        "wo_commonfile": [_mirror(filename, "Sup_RF_Week_NMHCQC_NMHC", path)],
    }
    audit = audit_dataset(dataset, enable_visual=False)
    rule_ids = {issue["rule_id"] for issue in audit["records"][0]["issues"]}

    assert "SUP_CYCLE_TIMELINESS" in rule_ids
