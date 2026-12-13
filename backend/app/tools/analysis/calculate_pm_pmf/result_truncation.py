"""PMF 工具共用的结果截断规则。"""

from typing import Any, Dict, Tuple


def truncate_data_for_llm(data: Any, max_tokens: int = 20000) -> Tuple[Any, bool]:
    """Truncate data to fit within token limit for LLM consumption."""
    import json

    def count_tokens(obj: Any) -> int:
        try:
            json_str = json.dumps(obj, ensure_ascii=False, default=str)
            return len(json_str) // 4
        except Exception:
            return len(str(obj)) // 4

    def truncate_dict(d: Dict[str, Any], remaining_tokens: int) -> Dict[str, Any]:
        truncated = {}
        keys = list(d.keys())

        for key in keys:
            if remaining_tokens <= 0:
                break
            value = d[key]
            value_tokens = count_tokens(value)

            if isinstance(value, dict):
                if value_tokens <= remaining_tokens - 10:
                    truncated[key] = value
                    remaining_tokens -= value_tokens
                else:
                    nested_truncated, _ = truncate_data_for_llm(value, remaining_tokens - 10)
                    if nested_truncated:
                        truncated[key] = nested_truncated
                        remaining_tokens -= count_tokens(nested_truncated)
            elif isinstance(value, list):
                if value_tokens <= remaining_tokens - 10:
                    truncated[key] = value
                    remaining_tokens -= value_tokens
                else:
                    truncated_list = []
                    for item in value:
                        if remaining_tokens <= 10:
                            break
                        item_tokens = count_tokens(item)
                        if item_tokens <= remaining_tokens - 5:
                            truncated_list.append(item)
                            remaining_tokens -= item_tokens
                    if truncated_list:
                        truncated[key] = truncated_list
                        truncated[f"{key}_truncated"] = True
                        truncated[f"{key}_original_count"] = len(value)
            else:
                if value_tokens <= remaining_tokens - 5:
                    truncated[key] = value
                    remaining_tokens -= value_tokens

        return truncated

    total_tokens = count_tokens(data)
    if total_tokens <= max_tokens:
        return data, False

    if isinstance(data, dict):
        truncated = truncate_dict(data, max_tokens)
        truncated["_truncated"] = True
        truncated["_original_token_count"] = total_tokens
        return truncated, True
    elif isinstance(data, list):
        truncated_list = []
        remaining_tokens = max_tokens - 100

        for item in data:
            if remaining_tokens <= 0:
                break
            item_tokens = count_tokens(item)
            if item_tokens <= remaining_tokens - 5:
                truncated_list.append(item)
                remaining_tokens -= item_tokens

        result = {
            "data": truncated_list,
            "_truncated": True,
            "_original_count": len(data),
            "_original_token_count": total_tokens
        }
        return result, True
    else:
        return data, True
