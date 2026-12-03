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
        f"请用简洁、自然、适合微信工作群的中文组织一条{title}。"
        f"同一污染物的全部高值{scope}合并为一条，不得拆成多条；写清数据小时、站点名称、PM2.5或PM10实时小时浓度（微克/立方米）；"
        "每个站点均按GB 3095—2026过渡限值达到轻度污染及以上、连续高值，"
        "并与所在区县其他站点的小时中位数比较判定为空间离群；"
        "regional 是同小时、同污染物全市有效站点的区域背景，含中位数、最高站浓度、站名和区县。"
        "可自然概括空间对比（如明显高于所在区县其他站点水平），判定口径是区县内相对离群，"
        "不要把告警站写成本站高于全市或全市最高；"
        "若告警站低于 regional 中的最高值，可补充区域背景（如周边区县整体更高、属区域传输叠加本地贡献，"
        "建议重点核查本地叠加源）；若告警站 is_regional_max 为 true，不要写成低于其他区县。"
        "严禁编造 regional 之外的数字，不要机械罗列全部判定字段。"
        "随后按证据中的county_name提醒对应属地加强上风向及站点周边污染源排查；"
        "county_name和station_type是站点目录提供的结构化事实，不得自行改判行政归属。"
        "气象证据包含温度、湿度、风向和风速时，用自然中文表达；缺测时明确写暂无可用气象观测。"
        "不要输出推理过程、JSON、Markdown或证据包原文。"
    )
    response = await llm.chat_anthropic(
        [{"role": "user", "content": f"请根据证据生成提醒：\n```json\n{evidence}\n```"}],
        system=system,
        max_tokens=1200,
    )
    message = llm.clean_thinking_tags(_extract_response_text(response)).strip()
    if not message:
        raise RuntimeError("LLM 未生成乡镇高值提醒")
    return message
