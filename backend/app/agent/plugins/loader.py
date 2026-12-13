"""插件目录加载：共享清单 + 项目清单 + 项目扩展 → 校验不变式 → 判定可用性。

失败隔离与 ZCode 一致：清单写错只拒绝该插件（``invalid_manifest`` 并告警），
其余插件与宿主模式照常工作；校验全部通过的部分才生效，不留部分组件。

清单文件按文件签名缓存；与注册表相关的可用性（工具是否注册、schema 体积）
每次加载重新判定——注册表在进程内静态，管理端运行时启停需立即反映。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Tuple

import structlog
from pydantic import ValidationError

from app.agent.plugins.models import (
    EMPTY_CATALOG,
    PLUGIN_HOST_MODE,
    PLUGIN_RESIDENT_SCHEMA_CHAR_CAP,
    AssistantEntry,
    AvailablePlugin,
    PluginCatalog,
    PluginManifest,
    UnavailablePlugin,
    UnavailableReason,
    schema_chars,
)
from app.project_config.loader import (
    ProjectConfigError,
    load_project_context,
    read_yaml_manifest,
    repository_root,
)
from app.project_config.models import PluginExtensionDeclaration, PluginsManifest

logger = structlog.get_logger(__name__)

SHARED_MANIFESTS_DIR = Path(__file__).resolve().parent / "manifests"


def _reserved_plugin_tool_names() -> frozenset[str]:
    """Host-reserved tool names a plugin must never carry (loader I4)."""
    from app.agent.workflow.capabilities import MEMORY_EDIT_TOOL_NAMES

    return frozenset(
        {
            "call_sub_agent",
            "run_agent_workflow",
            "submit_result",
            "escalate",
            "report_finding",
            "tool_search",
        }
        # 记忆三件套只供后台记忆整合器使用：交互面没有它们，经插件声明回到助手里
        # 会变成“写了不读”的死工具。
        | set(MEMORY_EDIT_TOOL_NAMES)
    )


# I4：委派、交付边界、检索入口与后台记忆工具属于宿主基础集或运行时动态注入，
# 不得由插件承载。
FORBIDDEN_PLUGIN_TOOL_NAMES = _reserved_plugin_tool_names()

# 不可用清单只在发生变化时告警一次，避免逐轮重复刷日志。
_last_reported_unavailable: Dict[str, tuple] = {}


@dataclass
class _Entry:
    id: str
    name: str
    source: str  # shared | project | extension
    manifest: Optional[PluginManifest] = None
    error: Optional[str] = None  # invalid_manifest 的具体原因
    extended: bool = False


def _registered_tool_schemas(tool_names: List[str]) -> Dict[str, Dict[str, Any]]:
    """用 planner 同一入口读取已注册、可见且有效的助手工具 schema。"""
    from app.agent.tool_adapter import get_tool_schemas

    return {
        schema["name"]: schema for schema in get_tool_schemas(
            mode=PLUGIN_HOST_MODE, allowed_tool_names=tool_names
        )
    }


def _registered_tool_schema(tool_name: str) -> Optional[Dict[str, Any]]:
    return _registered_tool_schemas([tool_name]).get(tool_name)


def _published_skill_ids() -> FrozenSet[str]:
    from app.agent.selection_context import active_skill_dirs
    from app.tools.utility.skill_management.skill_paths import iter_skill_documents

    ids = set()
    for directory in active_skill_dirs():
        for path in iter_skill_documents(directory):
            skill_id = path.parent.name if path.name == "SKILL.md" else path.stem
            ids.add(skill_id)
    return frozenset(ids)


def _format_validation_error(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}"
        for error in exc.errors()
    )


def _load_manifest_file(path: Path, expected_id: str) -> tuple[Optional[PluginManifest], Optional[str]]:
    """读取并校验一份清单。任何错误都转成说明文字，由调用方归入 invalid_manifest。"""
    try:
        raw = read_yaml_manifest(path)
    except ProjectConfigError as exc:
        return None, str(exc)
    try:
        manifest = PluginManifest.model_validate(raw)
    except ValidationError as exc:
        return None, _format_validation_error(exc)
    if manifest.id != expected_id:
        return None, f"manifest id {manifest.id!r} does not match {expected_id!r}"
    return manifest, None


def _load_entries(root: Path, project_id: str) -> Dict[str, _Entry]:
    """共享清单在前，项目清单按 id 整体替换共享清单。"""
    entries: Dict[str, _Entry] = {}
    if SHARED_MANIFESTS_DIR.is_dir():
        for path in sorted(SHARED_MANIFESTS_DIR.glob("*.yaml")):
            manifest, error = _load_manifest_file(path, path.stem)
            entries[path.stem] = _Entry(
                id=path.stem,
                name=manifest.name if manifest else path.stem,
                source="shared",
                manifest=manifest,
                error=error,
            )
    project_dir = root / "projects" / project_id / "plugins"
    if project_dir.is_dir():
        for plugin_dir in sorted(path for path in project_dir.iterdir() if path.is_dir()):
            manifest, error = _load_manifest_file(plugin_dir / "plugin.yaml", plugin_dir.name)
            entries[plugin_dir.name] = _Entry(
                id=plugin_dir.name,
                name=manifest.name if manifest else plugin_dir.name,
                source="project",
                manifest=manifest,
                error=error,
            )
    return entries


def _apply_extensions(entries: Dict[str, _Entry], extensions: Dict[str, PluginExtensionDeclaration]) -> None:
    """项目扩展把工具并入同名插件；合并后仍须满足规模约束。"""
    for plugin_id, extension in sorted(extensions.items()):
        entry = entries.get(plugin_id)
        if entry is None:
            entries[plugin_id] = _Entry(
                id=plugin_id,
                name=plugin_id,
                source="extension",
                error=f"extensions targets unknown plugin {plugin_id!r}",
            )
            continue
        if entry.manifest is None:
            continue
        tools = entry.manifest.tools
        # 并集合并：项目扩展的档位优先（可把共享的 deferred 工具提升为 resident）。
        resident = list(dict.fromkeys([*extension.resident, *tools.resident]))
        deferred = [
            name
            for name in dict.fromkeys([*extension.deferred, *tools.deferred])
            if name not in resident
        ]
        try:
            entry.manifest = entry.manifest.with_tools(resident=resident, deferred=deferred)
        except ValidationError as exc:
            entry.error = f"extension is invalid: {_format_validation_error(exc)}"
            entry.manifest = None
            continue
        entry.extended = bool(extension.resident or extension.deferred)


def _valid(entries: Iterable[_Entry]) -> List[_Entry]:
    return [entry for entry in entries if entry.error is None and entry.manifest is not None]


def _fail(entry: _Entry, detail: str) -> None:
    if entry.error is None:
        entry.error = detail


def _validate_forbidden_tools(entries: List[_Entry]) -> None:
    """I4：禁止项。"""
    from app.agent.prompts.tool_registry import (
        AGENT_HIDDEN_TOOL_NAMES,
        AGENT_INTERNAL_TOOL_NAMES,
    )

    forbidden = FORBIDDEN_PLUGIN_TOOL_NAMES | AGENT_HIDDEN_TOOL_NAMES | AGENT_INTERNAL_TOOL_NAMES
    for entry in entries:
        hits = [name for name in entry.manifest.all_tools if name in forbidden]
        if hits:
            _fail(entry, f"tools are reserved for the host and cannot belong to a plugin: {hits}")


def _validate_partition(entries: List[_Entry]) -> None:
    """I1：任一工具最多属于一个插件；冲突时保留 id 排序在前的声明方。"""
    owner: Dict[str, str] = {}
    rejected: set[str] = set()
    for entry in sorted(entries, key=lambda item: item.id):
        conflict = None
        for tool_name in entry.manifest.all_tools:
            first = owner.get(tool_name)
            if first is not None and first not in rejected:
                conflict = (tool_name, first)
                break
        if conflict is not None:
            rejected.add(entry.id)
            _fail(entry, f"tool {conflict[0]!r} is already declared by plugin {conflict[1]!r}")
            continue
        for tool_name in entry.manifest.all_tools:
            owner[tool_name] = entry.id


def _validate_dependencies(entries: List[_Entry], known: set[str]) -> None:
    """I3：requires 指向已声明的插件，且依赖无环。"""
    graph: Dict[str, List[str]] = {}
    for entry in entries:
        unknown = [name for name in entry.manifest.requires if name not in known]
        if unknown:
            _fail(entry, f"requires undeclared plugins: {unknown}")
            continue
        graph[entry.id] = list(entry.manifest.requires)

    state: Dict[str, int] = {}
    cycles: List[List[str]] = []
    stack: List[str] = []

    def visit(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for dependency in graph.get(node, []):
            if dependency not in graph:
                continue
            if state.get(dependency) == 1:
                cycles.append([*stack[stack.index(dependency):], dependency])
            elif state.get(dependency) is None:
                visit(dependency)
        stack.pop()
        state[node] = 2

    for node in sorted(graph):
        if state.get(node) is None:
            visit(node)

    for cycle in cycles:
        detail = f"circular requires: {' -> '.join(cycle)}"
        for entry in entries:
            if entry.id in cycle:
                _fail(entry, detail)


def _assistant_host_base(declared: PluginsManifest) -> Optional[FrozenSet[str]]:
    """兼容既有 host_modes 配置，仅 assistant 作为插件宿主。"""
    from app.agent.prompts.tool_registry import get_tools_by_mode

    assistant_base = None
    for host_mode in declared.host_modes:
        try:
            base = get_tools_by_mode(host_mode)
        except ValueError as exc:
            raise ProjectConfigError(
                f"plugins.host_modes references unknown mode {host_mode!r}"
            ) from exc
        if host_mode == PLUGIN_HOST_MODE:
            assistant_base = frozenset(base)
    return assistant_base


def _validate_host_base(entries: List[_Entry], base: FrozenSet[str]) -> None:
    """I2：插件工具不得与宿主模式的基础集重叠。"""
    from app.agent.runtime.mode_capabilities import WEB_ASSISTANT_HIDDEN_TOOLS

    for entry in entries:
        overlap = sorted(set(entry.manifest.all_tools) & (base | WEB_ASSISTANT_HIDDEN_TOOLS))
        if overlap:
            _fail(entry, f"tools already belong to host mode {PLUGIN_HOST_MODE!r}: {overlap}")


def _validate_skills(entries: List[_Entry], skill_ids: Callable[[], FrozenSet[str]]) -> None:
    """I5：skills 必须是已发布技能。

    同一技能允许被多个插件声明：技能是独立资源，插件只决定它在何时随目录出现，
    目录装配时按技能去重（先声明的插件优先），因此这里不再判归属唯一。
    """
    published = skill_ids()
    for entry in sorted(entries, key=lambda item: item.id):
        missing = [skill for skill in entry.manifest.skills if skill not in published]
        if missing:
            _fail(entry, f"skills are not published: {missing}")


def _topological_order(available: Iterable[AvailablePlugin]) -> List[AvailablePlugin]:
    """requires 排在被依赖插件之前；同层按 id 排序，保证顺序稳定。"""
    by_id = {plugin.id: plugin for plugin in available}
    order: List[AvailablePlugin] = []
    visited: Dict[str, int] = {}

    def visit(plugin: AvailablePlugin) -> None:
        if visited.get(plugin.id):
            return
        visited[plugin.id] = 1
        for dependency in sorted(plugin.requires):
            if dependency in by_id:
                visit(by_id[dependency])
        order.append(plugin)

    for plugin in sorted(available, key=lambda item: item.id):
        visit(plugin)
    return order


def _resolve_availability(
    entries: Dict[str, _Entry],
    declared: PluginsManifest,
    project_disabled_tools: Iterable[str],
    tool_schema: Optional[Callable[[str], Optional[Dict[str, Any]]]],
) -> Tuple[List[AvailablePlugin], List[UnavailablePlugin]]:
    """可用性三事实：声明成立 → 工具齐备且预算内 → 依赖可用。"""
    from app.agent.tool_adapter import apply_deferred_tool_stubs

    disabled_tools = set(project_disabled_tools)
    unavailable: List[UnavailablePlugin] = []
    candidates: List[_Entry] = []

    for entry in entries.values():
        if entry.error is not None:
            unavailable.append(
                UnavailablePlugin(entry.id, UnavailableReason.INVALID_MANIFEST, entry.error, entry.name)
            )
        elif entry.id not in declared.enabled:
            detail = (
                "项目已禁用该插件"
                if entry.id in declared.disabled
                else "项目未开放该插件"
            )
            unavailable.append(
                UnavailablePlugin(entry.id, UnavailableReason.NOT_ENABLED, detail, entry.name)
            )
        else:
            candidates.append(entry)

    names = sorted({name for entry in candidates for name in entry.manifest.all_tools} - disabled_tools)
    schemas = (
        {name: schema for name in names if (schema := tool_schema(name)) is not None}
        if tool_schema is not None
        else _registered_tool_schemas(names)
    )
    ready: List[AvailablePlugin] = []
    for entry in candidates:
        manifest = entry.manifest
        missing = [name for name in manifest.tools.resident if name not in schemas]
        if missing:
            unavailable.append(
                UnavailablePlugin(
                    entry.id,
                    UnavailableReason.TOOL_MISSING,
                    f"resident tools are not registered or are disabled: {missing}",
                    entry.name,
                )
            )
            continue
        # deferred 缺项只剔除该工具并告警，不影响插件可用（设计 §4.1）。
        deferred = tuple(name for name in manifest.tools.deferred if name in schemas)
        dropped = sorted(set(manifest.tools.deferred) - set(deferred))
        if dropped:
            logger.warning(
                "plugin_deferred_tool_dropped",
                plugin=entry.id,
                tools=dropped,
            )
        # 空壳规则：剪裁后一个可用工具都不剩的插件按缺工具处理，
        # 不允许"已启用但零可调用面"的静默空壳（deferred 默认档后新增）。
        if not manifest.tools.resident and not deferred:
            unavailable.append(
                UnavailablePlugin(
                    entry.id,
                    UnavailableReason.TOOL_MISSING,
                    "no declared tool is registered or enabled "
                    f"(all of {sorted(manifest.all_tools)} missing/disabled)",
                    entry.name,
                )
            )
            continue
        resident_chars = sum(schema_chars(schemas[name]) for name in manifest.tools.resident)
        if resident_chars > PLUGIN_RESIDENT_SCHEMA_CHAR_CAP:
            unavailable.append(
                UnavailablePlugin(
                    entry.id,
                    UnavailableReason.BUDGET_EXCEEDED,
                    f"resident tool schemas take {resident_chars} chars; "
                    f"cap is {PLUGIN_RESIDENT_SCHEMA_CHAR_CAP}",
                    entry.name,
                )
            )
            continue
        initial_deferred, _, _ = apply_deferred_tool_stubs(
            [schemas[name] for name in deferred], deferred_names=frozenset(deferred)
        )
        base_enabled = (
            entry.id in declared.default_enabled
            if declared.default_enabled is not None
            else manifest.default_enabled
        )
        ready.append(
            AvailablePlugin(
                manifest=manifest,
                source=entry.source,
                extended=entry.extended,
                resident=tuple(manifest.tools.resident),
                deferred=deferred,
                resident_schema_chars=resident_chars,
                base_enabled=base_enabled,
                deferred_schema_chars=sum(schema_chars(schema) for schema in initial_deferred),
            )
        )

    resolved: List[AvailablePlugin] = []
    resolved_ids: set[str] = set()
    for plugin in _topological_order(ready):
        blockers = [name for name in plugin.requires if name not in resolved_ids]
        if blockers:
            unavailable.append(
                UnavailablePlugin(
                    plugin.id,
                    UnavailableReason.DEPENDENCY_UNAVAILABLE,
                    f"requires unavailable plugins: {blockers}",
                    plugin.manifest.name,
                )
            )
        else:
            resolved.append(plugin)
            resolved_ids.add(plugin.id)

    unavailable.sort(key=lambda item: item.id)
    return resolved, unavailable


def _report(project_id: str, catalog: PluginCatalog) -> None:
    signature = tuple((item.id, item.reason.value, item.detail) for item in catalog.unavailable)
    if _last_reported_unavailable.get(project_id) == signature:
        return
    _last_reported_unavailable[project_id] = signature
    for item in catalog.unavailable:
        logger.warning(
            "plugin_unavailable",
            project=project_id,
            plugin=item.id,
            reason=item.reason.value,
            detail=item.detail,
        )
    logger.info(
        "plugin_catalog_loaded",
        project=project_id,
        available=[plugin.id for plugin in catalog.plugins],
        unavailable=[item.id for item in catalog.unavailable],
    )


def load_plugin_catalog(
    project_id: str,
    *,
    repo_root: Optional[Path] = None,
    tool_schema: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
    skill_ids: Callable[[], FrozenSet[str]] = _published_skill_ids,
) -> PluginCatalog:
    """构建项目的助手插件目录。项目未开放助手宿主时返回空目录。"""
    context = load_project_context(project_id, repo_root=repo_root)
    declared = context.manifest.backend.plugins
    if declared is None:
        return EMPTY_CATALOG
    base = _assistant_host_base(declared)
    if base is None:
        return EMPTY_CATALOG

    root = (repo_root or repository_root()).resolve()
    entries = _load_entries(root, project_id)
    _apply_extensions(entries, declared.extensions)
    # 每条不变式只校验此前全部通过的插件：已失败的插件不再参与划分与归属判定。
    loaded = list(entries.values())
    _validate_forbidden_tools(_valid(loaded))
    # Only plugins offered by this project participate in tool ownership.
    _validate_partition([entry for entry in _valid(loaded) if entry.id in declared.enabled])
    # 一个已声明但无效的依赖属于可用性问题，而非引用了不存在的清单。
    _validate_dependencies(_valid(loaded), set(entries))
    _validate_host_base(_valid(loaded), base)
    _validate_skills(_valid(loaded), skill_ids)

    plugins, unavailable = _resolve_availability(
        entries, declared, context.manifest.backend.disabled_tools, tool_schema
    )
    catalog = PluginCatalog(
        host_modes=(PLUGIN_HOST_MODE,),
        plugins=tuple(plugins),
        unavailable=tuple(unavailable),
        entries=assistant_entries(declared),
    )
    _report(project_id, catalog)
    return catalog


def assistant_entries(declared: Optional[PluginsManifest]) -> Tuple[AssistantEntry, ...]:
    if declared is None:
        return ()
    return tuple(
        AssistantEntry(
            id=entry.id,
            name=entry.name,
            description=entry.description,
            plugins=tuple(entry.plugins),
            default_enabled=tuple(entry.default_enabled),
            prompt=entry.prompt.strip(),
            first_turn_evidence=entry.first_turn_evidence,
        )
        for entry in declared.entries
    )


def assistant_entry_view(project_id: str, entry_id: Optional[str]) -> Optional[AssistantEntry]:
    """入口声明视图（场景说明 + first_turn_evidence 等声明字段）。

    只读项目声明，不加载工具目录；综合入口（general/空）与未声明入口返回 None。
    """
    if not entry_id or entry_id == "general":
        return None
    declared = load_project_context(project_id).manifest.backend.plugins
    for entry in assistant_entries(declared):
        if entry.id == entry_id:
            return entry
    return None


def assistant_entry_prompt(project_id: str, entry_id: Optional[str]) -> str:
    """入口的场景说明（只读项目声明，不加载工具目录），供助手提示词附加。"""
    entry = assistant_entry_view(project_id, entry_id)
    return entry.prompt if entry else ""
