"""广东标准报表：参评集合、比较值及平台名次的独立核对。"""
from collections import Counter
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN

from .report_members import audit_members

METRICS = {"pm2_5": "PM2.5", "pm10": "PM10", "no2": "NO2", "so2": "SO2",
           "co": "CO", "o3_8h": "O3-8h", "compositeindex": "综合指数", "finerate": "优良率"}


def number(value):
    try:
        value = Decimal(str(value).strip())
    except (ValueError, InvalidOperation):
        return None
    return value if value.is_finite() and value >= 0 else None


def change(current, previous, *, points=False, digits=1):
    """对应 ReportHelper.CompareRate 和 DifferenceValue，单位分别为 % 和百分点。"""
    now, base = number(current), number(previous)
    if now is None or base is None or (not points and not base):
        return None
    value = now - base if points else (now - base) * 100 / base
    return value.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_EVEN)


def projection(fields, compare, area):
    if not fields:
        return None
    result = list(fields)
    result.extend(["StationCode", "ValidDays"])
    if compare:
        result.append("ValidDays_Compare")
    if area == "city":
        result.append("CityCode")
    for raw in fields:
        token = raw.lower()
        if token not in METRICS and token != "pm2_5_decimal":
            continue
        if compare:
            result.extend([raw + "_Compare", raw + "_Increase"])
            if token in METRICS:
                result.append(token + "_Rank")
        elif token == "pm2_5":
            result.append("PM25Rank")
        elif token == "compositeindex":
            result.append("Rank")
    return list({field.lower(): field for field in result}.values())


def _lower(row):
    return {key.lower(): value for key, value in row.items()}


def _rate(value):
    if value == "--":
        return Decimal(0)
    try:
        val = Decimal(str(value).strip().rstrip("%"))
    except InvalidOperation:
        return None
    return val if val.is_finite() else None


def check_report(result, records, expected, *, area, name_codes=None, aggregates=(),
                 required_groups=(), compare=False, rank_type=0, fields=None, revise_type=0):
    """只将核对通过的排名放入默认视图。原始响应保留在报表包。"""
    meta = result["metadata"]
    expected = list(dict.fromkeys(map(str, expected)))
    identities, participants, groups = [], [], []
    city_names = {str(v): k for k, v in (name_codes or {}).items() if v}
    safe = []
    issues = []
    rank_fields = {}
    for raw in records:
        row = _lower(raw)
        name = str(row.get(area + "name") or row.get(area) or row.get("name") or "").strip()
        code = row.get(area + "code") or row.get(area + "_code") or row.get("stationcode")
        if area == "city":
            name = name.removesuffix("市")
        if name in aggregates:
            groups.append(name)
        else:
            mapped = (name_codes or {}).get(name)
            if code and mapped and str(code) != str(mapped):
                issues.append("编码与名称冲突")
                code = None
            else:
                code = code or mapped
            identities.append(str(code).strip() if code else None)
            participants.append(len(safe))
        clean = {k: v for k, v in raw.items() if not k.lower().endswith("rank")}
        if area == "city" and name not in aggregates and str(code) in city_names:
            clean["city"] = city_names[str(code)]
        safe.append(clean)
    audit = audit_members(expected, identities)
    meta["participants"] = audit
    meta["aggregate_rows"] = groups
    meta["rank_basis"] = "变化率" if compare and rank_type else "本期值"
    if not records:
        meta["data_is_complete_for_requested_scope"] = False
        return safe
    for key, label in (("missing", "缺少"), ("duplicates", "重复"), ("unexpected", "范围外")):
        if audit[key]:
            issues.append(label + "编码 " + "、".join(audit[key][:8]))
    if audit["unidentified_count"]:
        issues.append(f"身份无法核对 {audit['unidentified_count']} 行")
    for group in set(required_groups):
        if groups.count(group) != 1:
            issues.append(f"{group}汇总缺失或重复")

    normalized = [_lower(record) for record in records]
    if not audit["complete"] and not issues:
        issues.append("未能确定参评范围")
    # 名单与资格问题影响全部名次；单项值或比较字段异常只影响相关指标。
    roster_ok = result["status"] == "success" and audit["complete"] and not issues
    requested = {field.lower() for field in fields or []}
    participant_set = set(participants)
    for index, row in enumerate(normalized):
        target = safe[index]
        if index in participant_set:
            for field in (["validdays", "validdays_compare"] if compare else ["validdays"]):
                if field in row and not number(row[field]):
                    roster_ok = False
                    issues.append("本期或对比期有效天数无效")
                elif meta.get("is_check_valid") and field not in row:
                    roster_ok = False
                    issues.append("未返回有效天数，无法核实参评资格")
        if compare and not any(k.endswith("_compare") for k in row):
            issues.append("对比期字段缺失")
        if ("pm2_5_decimal" in requested or "pm2_5" in requested or "pm2_5" in row) and number(row.get("pm2_5_decimal")) is None:
            issues.append("PM2.5 小数均值缺失")
        for metric, label in METRICS.items():
            if metric in requested and number(row.get(metric)) is None:
                issues.append(label + "本期缺测")
            if not compare:
                continue
            for token in ([metric, "pm2_5_decimal"] if metric == "pm2_5" else [metric]):
                if token not in requested and not any(k in row for k in (token, token+"_compare", token+"_increase")):
                    continue
                digits = 2 if metric == "compositeindex" and revise_type == 1 else 1
                delta = change(row.get(token), row.get(token + "_compare"),
                               points=metric == "finerate", digits=digits)
                supplied = _rate(row.get(token + "_increase"))
                if delta is None or supplied != delta:
                    for key in list(target):
                        if key.lower() == token + "_increase":
                            del target[key]
                    issues.append(label + ("两期无效或分母为零" if delta is None else "变化值缺失或不一致"))
                else:
                    for key in list(target):
                        if key.lower() == token + "_increase":
                            target[key] = float(supplied)
    # 平台用严格优于当前值的行数加一。并列后跳号；综合名次的特殊破同分规则不在这里重建。
    specs = {"rank": ("compositeindex", "Rank"), "pm25rank": ("pm2_5_decimal", "PM25Rank")}
    if compare:
        specs = {field + "_rank": (field + ("_increase" if rank_type else ""), field + "_Rank")
                 for field in METRICS}
    for key, (metric, output) in specs.items():
        if not any(key in normalized[i] for i in participants):
            if key in requested:
                issues.append(output + "未返回")
            continue
        values = [(_rate if compare and rank_type else number)(_lower(safe[i]).get(metric))
                  for i in participants]
        ranks = [number(normalized[i].get(key)) for i in participants]
        if any(v is None for v in values):
            issues.append(key + "参评值缺失")
            continue
        ordered = sorted(set(values), reverse=metric.startswith("finerate"))
        counts = Counter(values)
        position, positions = 1, {}
        for value in ordered:
            positions[value] = position
            position += counts[value]
        if any(rank != positions[value] for rank, value in zip(ranks, values)):
            issues.append(key + "名次无法复核")
            continue
        rank_fields[output] = ranks

    if compare and rank_type == 1 and not rank_fields:
        issues.append("未取得可核对的变化排名")
    if issues:
        result["status"] = "partial"
        result["summary"] += "；" + "；".join(dict.fromkeys(issues))
    meta["data_is_complete_for_requested_scope"] = roster_ok and not issues
    meta["verified_rank_fields"] = list(rank_fields) if roster_ok else []
    if compare:
        meta["change_convention"] = "浓度、综合指数改善率为变化率取反，优良率按百分点差。PM2.5接口排名按修约值。"
    meta["report_issues"] = list(dict.fromkeys(issues))
    result["summary"] += f"；参评对象匹配 {audit['matched_count']}/{audit['expected_count']}"
    if "is_check_valid" in meta:
        result["summary"] += "；已请求平台有效性检查" if meta["is_check_valid"] else "；未请求平台有效性检查"
    if roster_ok and (rank_fields or not issues):
        for field, ranks in rank_fields.items():
            for i, rank in zip(participants, ranks):
                safe[i][field] = int(rank)
        if rank_fields:
            result["summary"] += "；仅展示已核对指标的名次，排名依据为" + meta["rank_basis"]
    else:
        result["summary"] += "；不能据此给出完整排名"
    if area == "station":
        scope = set(expected)
        return [safe[i] for i, code in zip(participants, identities) if code in scope]
    return safe
