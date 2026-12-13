# -*- coding: utf-8 -*-
"""江西噪声平台只读探针：目录预检、详情真实主键与 HTTP 分类回归。"""

from __future__ import annotations

import httpx
import pytest

from app.project_config.extensions.jiangxi.backend.noise.client import JiangxiNoiseDataClient
from scripts import probe_jiangxi_noise_apis as probe


def test_catalog_probe_reports_missing_client_route(monkeypatch):
    monkeypatch.delitem(JiangxiNoiseDataClient.API_ROUTES, "station_dynamic_online")

    with pytest.raises(ValueError, match="station_dynamic_online") as exc_info:
        probe.build_catalog_probes()

    assert "目录与客户端路由表不一致" in str(exc_info.value)


def test_first_item_id_reads_platform_paged_envelope():
    payload = {
        "success": True,
        "result": {"items": [{"Id": "42"}, {"id": 43}], "totalCount": 2},
    }
    assert probe._first_item_id(payload) == 42


@pytest.mark.parametrize(
    "payload",
    [None, {}, {"result": []}, {"result": {"items": []}}, {"result": {"items": [{"id": 0}]}}],
)
def test_first_item_id_rejects_missing_or_invalid_record(payload):
    assert probe._first_item_id(payload) is None


def test_probe_does_not_equate_404_with_undeployed_route():
    assert probe.classify(404, {"success": False}) == "待复核(路由或资源不存在)"


def test_probe_distinguishes_business_403_from_authorization_failure():
    business = {"error": {"message": "请至少选择一个监测站点"}}
    assert probe.classify(403, business) == "已发版(业务校验拒绝)"
    assert probe.classify(403, {}) == "认证/授权问题"
    assert probe.classify(401, {}) == "认证/授权问题"


def _install_probe_transport(monkeypatch, handler):
    async_client = httpx.AsyncClient

    def create_client(**kwargs):
        return async_client(**kwargs, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(probe.httpx, "AsyncClient", create_client)


@pytest.mark.asyncio
async def test_run_uses_real_id_from_preceding_list(monkeypatch):
    detail_path = JiangxiNoiseDataClient.API_ROUTES["opa_organization"][1]
    list_path = JiangxiNoiseDataClient.API_ROUTES["opa_organization_paged"][1]
    monkeypatch.setattr(
        probe,
        "build_catalog_probes",
        lambda: [
            ("opa_organization_paged", "GET", list_path, {}),
            ("opa_organization", "GET", detail_path, {"id": 1}),
        ],
    )
    monkeypatch.setattr(probe, "EXTRA_PROBES", [])
    detail_ids: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == list_path:
            return httpx.Response(
                200,
                json={"success": True, "result": {"items": [{"id": 42}], "totalCount": 43}},
            )
        if request.url.path == detail_path:
            detail_ids.append(request.url.params["id"])
            return httpx.Response(200, json={"success": True, "result": {"id": 42}})
        return httpx.Response(404, json={"success": False})

    _install_probe_transport(monkeypatch, handler)
    exit_code = await probe.run(
        "http://platform",
        {"JIANGXI_NOISE_AUTH_TOKEN": "static-token"},
        timeout=5,
    )

    assert exit_code == 0
    assert detail_ids == ["42"]


@pytest.mark.asyncio
async def test_run_skips_detail_when_list_has_no_data(monkeypatch, capsys):
    detail_path = JiangxiNoiseDataClient.API_ROUTES["opa_organization"][1]
    list_path = JiangxiNoiseDataClient.API_ROUTES["opa_organization_paged"][1]
    monkeypatch.setattr(
        probe,
        "build_catalog_probes",
        lambda: [
            ("opa_organization_paged", "GET", list_path, {}),
            ("opa_organization", "GET", detail_path, {"id": 1}),
        ],
    )
    monkeypatch.setattr(probe, "EXTRA_PROBES", [])
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        return httpx.Response(
            200,
            json={"success": True, "result": {"items": [], "totalCount": 0}},
        )

    _install_probe_transport(monkeypatch, handler)
    exit_code = await probe.run(
        "http://platform",
        {"JIANGXI_NOISE_AUTH_TOKEN": "static-token"},
        timeout=5,
    )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert detail_path not in requested_paths
    assert "未返回可用记录 ID" in output
    assert "1 条详情因无测试数据跳过" in output
