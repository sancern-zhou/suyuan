# -*- coding: utf-8 -*-
"""供给脚本的下级边界模式：_full 优先、无下级行政区回退单要素轮廓、非法载荷不落盘。"""

import json
import urllib.error

import pytest

from app.tools.visualization.create_business_chart import provision_boundaries as pb

DATAV = "https://geo.datav.aliyun.com/areas_v3/bound/"


def _collection(names, level):
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"adcode": 440100 + index, "name": name, "level": level},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[113, 23], [113.5, 23.5], [113, 23.5], [113, 23]]],
                },
            }
            for index, name in enumerate(names)
        ],
    }


def _payload(data):
    # 数据源响应过小会被判为接口异常，合法载荷补齐到阈值以上。
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b" " * 1024


def _serve(monkeypatch, payloads):
    """按数据源文件名提供响应；未登记的地址一律返回 404。"""
    def fake_download(url):
        name = url.removeprefix(DATAV)
        if name not in payloads:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return payloads[name]

    monkeypatch.setattr(pb, "_download_bytes", fake_download)


def test_sub_boundaries_prefers_full_and_falls_back_to_outline(tmp_path, monkeypatch):
    _serve(monkeypatch, {
        "440100_full.json": _payload(_collection(["荔湾区", "越秀区"], "district")),
        "441900.json": _payload(_collection(["东莞市"], "city")),
    })
    results = pb.provision_sub_boundaries(
        ["440100", "441900", "440100"], tmp_path / "out", tmp_path / "cache"
    )

    # 重复 adcode 只产出一次；无 _full 的东莞回退为市域单要素轮廓。
    assert [path.name for path, _ in results] == ["440100.geojson", "441900.geojson"]
    assert [summary["features"] for _, summary in results] == [2, 1]
    assert [summary["outline_only"] for _, summary in results] == [False, True]
    assert results[0][1]["level"] == "district"
    assert results[1][1]["name"] == "东莞市"
    stored = json.loads((tmp_path / "out" / "440100.geojson").read_text(encoding="utf-8"))
    assert [feature["properties"]["name"] for feature in stored["features"]] == ["荔湾区", "越秀区"]


def test_sub_boundaries_rejects_invalid_payload_without_writing_files(tmp_path, monkeypatch):
    _serve(monkeypatch, {
        "440100_full.json": _payload(_collection(["荔湾区"], "district")),
        "440300_full.json": b"<Error><Code>NoSuchKey</Code></Error>" + b" " * 1024,
    })

    # 第二个 adcode 不是合法 JSON：整体失败，第一个也不落盘。
    with pytest.raises(ValueError, match="440300"):
        pb.provision_sub_boundaries(["440100", "440300"], tmp_path / "out", tmp_path / "cache")
    assert not (tmp_path / "out").exists()


def test_sub_boundaries_build_offline_from_cache(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "440100_full.json").write_bytes(_payload(_collection(["荔湾区"], "district")))
    (source / "441900.json").write_bytes(_payload(_collection(["东莞市"], "city")))

    def no_network(url):
        raise AssertionError(f"offline mode must not download {url}")

    monkeypatch.setattr(pb, "_download_bytes", no_network)
    results = pb.provision_sub_boundaries(
        ["440100", "441900"], tmp_path / "out", tmp_path / "cache", from_cache=source
    )
    assert [summary["outline_only"] for _, summary in results] == [False, True]

    # 缓存目录两种文件都没有时报缺文件，不回退到网络。
    with pytest.raises(FileNotFoundError):
        pb.provision_sub_boundaries(["445300"], tmp_path / "out", tmp_path / "cache", from_cache=source)


def test_main_sub_boundary_mode_validates_arguments(tmp_path):
    with pytest.raises(SystemExit):
        pb.main(["--adcodes", "440100"])  # 缺 --out-dir
    with pytest.raises(SystemExit):
        pb.main(["--out-dir", str(tmp_path)])  # 缺 --adcodes
    with pytest.raises(SystemExit):
        pb.main(["--adcodes", "44010", "--out-dir", str(tmp_path)])  # adcode 不是 6 位
    with pytest.raises(SystemExit):
        pb.main(["--no-network", "--adcodes", "440100", "--out-dir", str(tmp_path)])  # 缺 --from-cache


def test_main_sub_boundary_mode_reports_summary(tmp_path, monkeypatch, capsys):
    _serve(monkeypatch, {"440100_full.json": _payload(_collection(["荔湾区", "越秀区"], "district"))})
    out = tmp_path / "out"

    code = pb.main(["--adcodes", "440100", "--out-dir", str(out), "--cache-dir", str(tmp_path / "cache")])

    assert code == 0
    assert "440100.geojson  2 features  level=district" in capsys.readouterr().out
