"""仅供江苏 5030i PM10 冻结案例离线对照，不注册生产入口。"""
import json

from app.services.jiangsu_fault_reason_graph import graph_from_dict
from app.services.jiangsu_fault_reason_graph.knowledge_review import (
    review_overview, review_relations, validate_local_package,
)
from app.services.jiangsu_fault_reason_graph.render import TITLE
from app.services.jiangsu_fault_reason_graph.retrieve import ClueGroup
from app.utils.path_config import PROJECT_ROOT

ROOT = PROJECT_ROOT / "projects/jiangsu-ops/fault_reason_graph"
FLOW = ClueGroup(("phenomenon.pm.flow_alarm",), factor="PM10", device_model="TE-SHARP5030i")
LOCAL_EDGES = {"e.spot_change.check_log", "e.sharp.check_zero"}


def _read(folder):
    return json.loads((ROOT / folder / "sharp5030i_pm10.json").read_text(encoding="utf-8"))


def render_arms(*, project: str, group: ClueGroup) -> dict[str, str]:
    """用冻结时已知的项目、因子、型号、现象校验范围，禁止空结果冒充 A。"""
    if project != "jiangsu-ops" or group != FLOW:
        raise ValueError("仅适用江苏 SHARP5030i PM10 单一流量报警")
    graph = graph_from_dict(_read("models"))
    local = _read("local")
    validate_local_package(graph, local, project=project, repository=True)
    cards = review_overview(review_relations(graph, group, project=project, local=local))
    observations = [s for c in cards for s in c["local"]]
    if len(cards) != 3 or len(observations) != 2 or {s["id"] for s in observations} != LOCAL_EDGES:
        raise ValueError("冻结候选或江苏观察缺失、撤回或变化")
    lines = [TITLE, "厂家手册与研判建议"]
    for card in cards:
        lines.append(card["candidate"] + "｜" + card["manual"]["text"])
    manual = "\n".join(lines)
    lines.append("江苏运行观察（草稿）")
    lines.extend(s["text"] for s in observations)
    combined = "\n".join(lines)
    if len(combined) > 350:
        raise ValueError("超出单异常实验预算，停止本轮，禁止截断")
    return {"A": "", "B": manual, "C": combined}


def arm_matches(content: str, arm: str, texts: dict[str, str]) -> bool:
    """核对最终请求的可见文本，B 是 C 的前缀，不能只查子串。"""
    expected = texts[arm]
    local_lines = texts["C"][len(texts["B"]):].strip().splitlines()
    if arm != "C" and any(line in content for line in local_lines):
        return False
    if arm == "A":
        return TITLE not in content and all(line not in content for line in texts["B"].splitlines())
    return (expected in content and
            all(content.count(line) == 1 for line in expected.splitlines()))
