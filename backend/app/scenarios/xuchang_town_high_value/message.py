"""LLM 根据高值与气象证据组织提醒文案，代码不拼接业务句子。"""

from __future__ import annotations

import json
from typing import Any

from app.scenarios.xuchang_pollution_cause.notification import _extract_response_text


def message_evidence(group: dict[str, Any], weather: dict[str, Any]) -> dict[str, Any]:
    return {
        "hour": group["hour"].isoformat(),
        "pollutant": group["pollutant"],
        "delivery_mode": group["delivery_mode"],
        "regional": group.get("regional"),
        "stations": group["stations"],
        "weather": weather,
    }


async def render_message(
    group: dict[str, Any], weather: dict[str, Any], *, llm: Any | None = None
) -> str:
    if llm is None:
        from app.services.llm_service import llm_service
        llm = llm_service
    evidence = json.dumps(message_evidence(group, weather), ensure_ascii=False, indent=2)
    alert_scope = group.get("alert_scope")
    is_shengkong = alert_scope == "shengkong"
    is_supplement = alert_scope == "supplement"
    if is_shengkong:
        title, scope = "【省控高值提醒】", "省控站"
    elif is_supplement:
        title, scope = "【高值补充提醒】", "高值站"
    else:
        title, scope = "【乡镇高值提醒】", "乡镇及办事处站"
    system = (
        "你是许昌市空气质量站点高值提醒编辑。证据包是唯一事实来源，不得补充、推断或修改任何数字。"
        f"请用简洁、直接、适合微信工作群的中文输出一条{title}，全文控制在3句、约120个汉字以内。"
        "写法："
        "首句交代当前气象，写风向和气温，有风速可一并带出；气象缺测时写“暂无可用气象观测”，不得编造。"
        "次句概括高值，写清数据小时、涉及区县、污染物和最高站及其浓度；同区县多站或同类站较多时用“XX等N个站”概括，"
        "不要逐个罗列站点，更不要反复使用“XX站点PM2.5浓度实时小时数据为XX微克/立方米”这类完整长句。"
        f"同一污染物的全部高值{scope}合并为一条，不得拆成多条；浓度单位统一写微克/立方米。"
        "可自然带一句空间对比（如明显高于所在区县其他站点水平），判定口径是区县内相对离群，"
        "不要把告警站写成本站高于全市或全市最高；若告警站低于 regional 中的最高值，可简单说明区域整体偏高，"
        "若 is_regional_max 为 true，不要写成低于其他区县。严禁编造 regional 之外的数字，不要机械罗列判定字段。"
        "末句按证据中的 county_name 点名属地，用一句话给出处置建议（如“请XX重点排查上风向及周边污染源、从严管控工地扬尘”），"
        "多个区县用“、”连接，结尾不超过25字。"
        "county_name 和 station_type 是站点目录提供的结构化事实，不得自行改判行政归属。"
        "不要输出推理过程、列表、JSON、Markdown或证据包原文。"
    )
    response = await llm.chat_anthropic(
        [{"role": "user", "content": f"请根据证据生成提醒：\n```json\n{evidence}\n```"}],
        system=system,
        max_tokens=500,
    )
    message = llm.clean_thinking_tags(_extract_response_text(response)).strip()
    if not message:
        raise RuntimeError("LLM 未生成乡镇高值提醒")
    # 少数模型会漏掉标题；微信 RPA 只对以【开头的文案不叠加全局前缀，这里补齐。
    if not message.startswith("【"):
        message = f"{title}{message}"
    return message
