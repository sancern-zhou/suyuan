"""插件清单模型与目录类型（设计 §3、§4.1、§12）。

插件是最小能力包：同一授权边界、共同使用、带附着方法的一组工具。清单只声明
能力——刻意不设人格、记忆、模型档位、专属界面与激活策略，未知字段一律拒绝。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Dict, Mapping, Optional, Tuple

from pydantic import Field, field_validator, model_validator

from app.project_config.models import StrictModel, unique

PLUGIN_HOST_MODE = "assistant"
PLUGIN_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,47}$")

# 规模约束（设计 §3.1）。
MAX_NAME_CHARS = 20
MAX_DESCRIPTION_CHARS = 160
MAX_RESIDENT_TOOLS = 12
MAX_DEFERRED_TOOLS = 40
MAX_PLUGIN_TOOLS = 25

# 单工具超时（设计 §21.3）：缺省 120 秒，清单可按工具覆盖。
DEFAULT_TOOL_TIMEOUT_SECONDS = 120
MIN_TOOL_TIMEOUT_SECONDS = 1
MAX_TOOL_TIMEOUT_SECONDS = 600

# 预算（设计 §12）。
PLUGIN_RESIDENT_SCHEMA_CHAR_CAP = 30_000
HOST_TOOL_SCHEMA_TOTAL_CAP = 65_000


class PluginRisk(str, Enum):
    """授权边界：``publish`` 插件的工具每次调用前需要用户确认（设计 §8.3）。"""

    READ = "read"
    WRITE = "write"
    PUBLISH = "publish"


class PluginTools(StrictModel):
    """工具档位（设计 §3.1，对标 ZCode shouldDefer/alwaysLoad）。

    deferred 是默认档：启用插件只进 ``tool_search`` 检索目录（存根常驻），
    不默认常驻全 schema。resident 是显式逃生舱（ZCode ``alwaysLoad``）：
    只放高频锚点与 ≤600 字符存根豁免线以下的小工具，可为空。
    """

    resident: list[str] = Field(default_factory=list, max_length=MAX_RESIDENT_TOOLS)
    deferred: list[str] = Field(default_factory=list, max_length=MAX_DEFERRED_TOOLS)

    _unique_resident = field_validator("resident")(unique)
    _unique_deferred = field_validator("deferred")(unique)

    @model_validator(mode="after")
    def validate_partition(self):
        if set(self.resident) & set(self.deferred):
            raise ValueError("plugin tools cannot be both resident and deferred")
        if len(self.resident) + len(self.deferred) > MAX_PLUGIN_TOOLS:
            raise ValueError(
                f"plugin declares {len(self.resident) + len(self.deferred)} tools; "
                f"at most {MAX_PLUGIN_TOOLS} are allowed"
            )
        if not self.resident and not self.deferred:
            raise ValueError("plugin must declare at least one tool (resident or deferred)")
        return self


class PluginManifest(StrictModel):
    id: str
    name: str = Field(min_length=1, max_length=MAX_NAME_CHARS)
    description: str = Field(min_length=1, max_length=MAX_DESCRIPTION_CHARS)
    version: int = Field(ge=1)
    risk: PluginRisk
    # 项目未给出 default_enabled 列表时的用户缺省值（ZCode defaultEnabled）。
    default_enabled: bool = True
    tools: PluginTools
    tools_timeout: Dict[str, int] = Field(default_factory=dict)
    requires: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not PLUGIN_ID_PATTERN.fullmatch(value):
            raise ValueError(
                f"invalid plugin id: {value!r} (expected ^[a-z][a-z0-9_]{{1,47}}$)"
            )
        return value

    @field_validator("name", "description")
    @classmethod
    def validate_non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("tools_timeout")
    @classmethod
    def validate_timeouts(cls, value: Dict[str, int]) -> Dict[str, int]:
        for tool_name, seconds in value.items():
            if not MIN_TOOL_TIMEOUT_SECONDS <= seconds <= MAX_TOOL_TIMEOUT_SECONDS:
                raise ValueError(
                    f"tools_timeout[{tool_name!r}] must be between "
                    f"{MIN_TOOL_TIMEOUT_SECONDS} and {MAX_TOOL_TIMEOUT_SECONDS} seconds"
                )
        return value

    @model_validator(mode="after")
    def validate_references(self):
        unique(self.requires)
        unique(self.skills)
        if self.id in self.requires:
            raise ValueError("plugin cannot require itself")
        unknown = set(self.tools_timeout) - set(self.all_tools)
        if unknown:
            raise ValueError(
                f"tools_timeout references tools outside the plugin: {sorted(unknown)}"
            )
        return self

    @property
    def all_tools(self) -> Tuple[str, ...]:
        return (*self.tools.resident, *self.tools.deferred)

    def with_tools(self, *, resident, deferred) -> "PluginManifest":
        """返回替换工具集后的新清单（项目扩展合并后重新校验规模约束）。"""
        payload = self.model_dump()
        payload["tools"] = {"resident": list(resident), "deferred": list(deferred)}
        return PluginManifest.model_validate(payload)


class UnavailableReason(str, Enum):
    NOT_ENABLED = "not_enabled"
    INVALID_MANIFEST = "invalid_manifest"
    TOOL_MISSING = "tool_missing"
    DEPENDENCY_UNAVAILABLE = "dependency_unavailable"
    BUDGET_EXCEEDED = "budget_exceeded"


@dataclass(frozen=True)
class UnavailablePlugin:
    """声明过但当前不可用的插件：不进工具集，但对外列出原因，不静默吞掉。"""

    id: str
    reason: UnavailableReason
    detail: str
    name: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name or self.id,
            "reason": self.reason.value,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class AvailablePlugin:
    manifest: PluginManifest
    source: str  # shared | project
    extended: bool  # 项目是否对共享清单做了工具扩展
    # 进过注册表核验的工具集：resident 全部可用，deferred 已剔除未注册项。
    resident: Tuple[str, ...]
    deferred: Tuple[str, ...]
    resident_schema_chars: int
    # 没有用户覆盖时是否启用：项目 default_enabled 列表优先，其次清单 default_enabled。
    base_enabled: bool
    deferred_schema_chars: int = 0

    @property
    def initial_schema_chars(self) -> int:
        # 每条 schema 分摊两个字符（列表边界或 ``, `` 分隔符）。
        return self.resident_schema_chars + self.deferred_schema_chars + 2 * (len(self.resident) + len(self.deferred))

    @property
    def id(self) -> str:
        return self.manifest.id

    @property
    def risk(self) -> PluginRisk:
        return self.manifest.risk

    @property
    def requires(self) -> Tuple[str, ...]:
        return tuple(self.manifest.requires)

    @property
    def publish_tools(self) -> Tuple[str, ...]:
        if self.manifest.risk is not PluginRisk.PUBLISH:
            return ()
        return (*self.resident, *self.deferred)

    def timeout_for(self, tool_name: str) -> int:
        return self.manifest.tools_timeout.get(tool_name, DEFAULT_TOOL_TIMEOUT_SECONDS)


@dataclass(frozen=True)
class AssistantEntry:
    """助手入口预设：同一助手运行时的一组能力默认集合，不是新的 Agent 模式。"""

    id: str
    name: str
    description: str = ""
    plugins: Tuple[str, ...] = ()
    default_enabled: Tuple[str, ...] = ()
    prompt: str = ""
    # 该入口首轮对话是否固定预取知识证据包（声明模型同名字段的运行时透传）。
    first_turn_evidence: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "name": self.name, "description": self.description}


@dataclass(frozen=True)
class PluginCatalog:
    """一个项目的插件全貌：可用插件与不可用原因。项目未开放插件机制时两者皆空。"""

    host_modes: Tuple[str, ...]
    plugins: Tuple[AvailablePlugin, ...]
    unavailable: Tuple[UnavailablePlugin, ...]
    entries: Tuple[AssistantEntry, ...] = ()

    @property
    def declared(self) -> bool:
        return bool(self.host_modes)

    def get(self, plugin_id: str) -> Optional[AvailablePlugin]:
        for plugin in self.plugins:
            if plugin.id == plugin_id:
                return plugin
        return None

    def unavailable_reason(self, plugin_id: str) -> Optional[UnavailablePlugin]:
        for item in self.unavailable:
            if item.id == plugin_id:
                return item
        return None

    def entry(self, entry_id: Optional[str]) -> Optional[AssistantEntry]:
        """入口 id → 预设；空值与 'general' 指内置综合入口（全部项目开放插件）。"""
        if not entry_id or entry_id == "general":
            return None
        return next((item for item in self.entries if item.id == entry_id), None)

    def for_entry(self, entry_id: Optional[str]) -> "PluginCatalog":
        """按入口收敛可用插件并重算默认启用；未知入口回退综合入口。"""
        entry = self.entry(entry_id)
        if entry is None:
            return self
        allowed = set(entry.plugins)
        defaults = set(entry.default_enabled)
        plugins = tuple(
            replace(plugin, base_enabled=plugin.id in defaults)
            for plugin in self.plugins
            if plugin.id in allowed
        )
        moved = tuple(
            UnavailablePlugin(
                plugin.id, UnavailableReason.NOT_ENABLED, "该能力属于其他入口", plugin.manifest.name
            )
            for plugin in self.plugins
            if plugin.id not in allowed
        )
        return PluginCatalog(
            host_modes=self.host_modes,
            plugins=plugins,
            unavailable=tuple(sorted([*self.unavailable, *moved], key=lambda item: item.id)),
            entries=self.entries,
        )


EMPTY_CATALOG = PluginCatalog(host_modes=(), plugins=(), unavailable=())


@dataclass(frozen=True)
class EnabledPlugins:
    """一次运行实际生效的插件工具集（requires 在前，按插件 id 稳定排序）。"""

    plugins: Tuple[AvailablePlugin, ...]
    resident_tools: Tuple[str, ...] = ()
    deferred_tools: Tuple[str, ...] = ()
    tool_timeouts: Mapping[str, int] = field(default_factory=dict)
    plugin_by_tool: Mapping[str, str] = field(default_factory=dict)
    publish_tools: Tuple[str, ...] = ()
    resident_schema_chars: int = 0

    def plugin_id_for(self, tool_name: str) -> Optional[str]:
        return self.plugin_by_tool.get(tool_name)

    def restricted_to(self, tool_names) -> "EnabledPlugins":
        """只保留实际注入执行注册表的工具（注册表缺项时不留悬空工具名）。"""
        keep = set(tool_names)
        return EnabledPlugins(
            plugins=self.plugins,
            resident_tools=tuple(n for n in self.resident_tools if n in keep),
            deferred_tools=tuple(n for n in self.deferred_tools if n in keep),
            tool_timeouts={
                n: t for n, t in self.tool_timeouts.items() if n in keep
            },
            plugin_by_tool={
                n: p for n, p in self.plugin_by_tool.items() if n in keep
            },
            publish_tools=tuple(n for n in self.publish_tools if n in keep),
            resident_schema_chars=self.resident_schema_chars,
        )


def schema_chars(schema: Mapping[str, Any]) -> int:
    return len(json.dumps(schema, ensure_ascii=False, default=str))
