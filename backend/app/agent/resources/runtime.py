"""Per-tool resource publication and durable change notifications."""
from __future__ import annotations

from collections.abc import AsyncIterable, Iterable
from dataclasses import dataclass, field
from typing import Any

from .contracts import ResourceDeclaration
from .normalizer import normalize_tool_resources


def event_turn_sequence(event_data: dict[str, Any]) -> int:
    try:
        return int(event_data.get("iteration") or 0)
    except (TypeError, ValueError):
        return 0


def _successful_result(event: dict[str, Any]) -> dict[str, Any] | None:
    if event.get("type") != "tool_result":
        return None
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    if data.get("is_error") or data.get("success") is False:
        return None
    result = data.get("result") if isinstance(data.get("result"), dict) else data
    if not isinstance(result, dict) or result.get("success") is False:
        return None
    return result


def groupby_group_key(
    declarations: Iterable[ResourceDeclaration],
) -> dict[str, list[ResourceDeclaration]]:
    grouped: dict[str, list[ResourceDeclaration]] = {}
    for declaration in declarations:
        grouped.setdefault(declaration.group_key, []).append(declaration)
    return grouped


@dataclass(frozen=True)
class ResourceEventResult:
    catalog_version: int
    changed_resource_ids: list[str] = field(default_factory=list)
    rejected: list[dict[str, str]] = field(default_factory=list)
    focus_resource_id: str | None = None
    changed_group_ids: list[str] = field(default_factory=list)

    def changed_event(self, session_id: str, run_id: str) -> dict[str, Any]:
        data = {
            "session_id": session_id,
            "run_id": run_id,
            "resource_version": self.catalog_version,
            "changed_resource_ids": self.changed_resource_ids,
            "resource_group_ids": self.changed_group_ids,
            **({"rejected": self.rejected} if self.rejected else {}),
        }
        if self.focus_resource_id:
            data["focus_resource_id"] = self.focus_resource_id
        return {
            "type": "resources_changed",
            "data": data,
        }


class RunResourceAccumulator:
    """Validation helper retained as a run-scoped rejection ledger."""

    def __init__(self, *, run_id: str):
        self.run_id = run_id
        self.rejected: list[dict[str, str]] = []

    def capture(
        self, event: dict[str, Any], *, turn_sequence: int
    ) -> dict[str, list[ResourceDeclaration]]:
        del turn_sequence
        result = _successful_result(event)
        if result is None:
            return {}
        resources, rejected = normalize_tool_resources(result=result)
        self.rejected = [*self.rejected, *rejected][-50:]
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        tool_name = str(data.get("tool_name") or event.get("tool_name") or "")
        if tool_name:
            resources = [
                item.model_copy(update={"tool_name": tool_name}) for item in resources
            ]
        return groupby_group_key(resources)


async def persist_tool_result_resources(
    service,
    session_id: str,
    run_id: str,
    event: dict[str, Any],
    *,
    turn_sequence: int,
) -> ResourceEventResult | None:
    """Publish all explicit groups in one successful tool result."""
    result = _successful_result(event)
    if result is None:
        return None
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    tool_name = str(data.get("tool_name") or event.get("tool_name") or "")
    presentation = result.get("presentation") if isinstance(result.get("presentation"), dict) else {}
    focus_requested = (
        tool_name == "publish_session_file"
        or bool(result.get("visuals"))
        or presentation.get("action") == "open"
    )
    tracking = result.get("resource_tracking")
    if isinstance(tracking, dict) and tracking.get("durable") is True:
        resource_ids = list(tracking.get("resource_ids") or [])
        return ResourceEventResult(
            catalog_version=int(tracking.get("version") or 0),
            changed_resource_ids=resource_ids,
            changed_group_ids=list(tracking.get("resource_group_ids") or []),
            rejected=list(tracking.get("rejected") or []),
            focus_resource_id=(
                tracking.get("focus_resource_id") or (resource_ids[0] if resource_ids else None)
                if focus_requested
                else None
            ),
        )

    declarations, rejected = normalize_tool_resources(result=result)
    if not declarations and not rejected:
        return None
    if rejected:
        raise ValueError(f"invalid resource declarations: {rejected}")
    if tool_name:
        declarations = [
            item.model_copy(update={"tool_name": tool_name}) for item in declarations
        ]
    from .office_preview import attach_office_preview_declarations

    from .resource_service import (
        chart_publication_identity,
        project_inline_chart,
        select_inline_chart_member,
    )

    declarations = await attach_office_preview_declarations(declarations)
    tool_call_id = data.get("tool_call_id") or data.get("tool_use_id") or event.get("tool_call_id")
    published = []
    chart_index = 0
    for group_key, members in groupby_group_key(declarations).items():
        options = {}
        if tool_call_id and select_inline_chart_member(members) is not None:
            options["publication_id"] = chart_publication_identity(
                run_id, tool_name, turn_sequence, tool_call_id, chart_index,
            )
            chart_index += 1
        published.append(
            await service.publish_group(
                session_id,
                run_id,
                group_key,
                members,
                turn_sequence=turn_sequence,
                **options,
            )
        )
    if not published:
        return ResourceEventResult(
            catalog_version=await service.catalog_version(session_id),
            rejected=rejected,
        )
    changed_resources = [
        resource
        for publication in published
        for resource in publication.resources
    ]
    references = [
        reference for resource in changed_resources
        if (reference := project_inline_chart(resource)) is not None
    ]
    if references:
        result["chart_references"] = references
    preferred_resource_key = str(presentation.get("resource_key") or "").strip()
    focus_resource = next(
        (
            resource
            for resource in changed_resources
            if preferred_resource_key and resource.resource_key == preferred_resource_key
        ),
        None,
    ) or next(
        (resource for resource in changed_resources if resource.relation == "primary"),
        changed_resources[0] if changed_resources else None,
    )
    return ResourceEventResult(
        catalog_version=max(item.catalog_version for item in published),
        changed_resource_ids=[resource.resource_id for resource in changed_resources],
        changed_group_ids=sorted({resource.group_id for resource in changed_resources}),
        rejected=rejected,
        focus_resource_id=(
            focus_resource.resource_id
            if focus_requested and focus_resource is not None
            else None
        ),
    )


def resource_error_event(
    session_id: str, run_id: str, error: Exception | str
) -> dict[str, Any]:
    return {
        "type": "resource_error",
        "data": {
            "session_id": session_id,
            "run_id": run_id,
            "error": "resource_persistence_failed",
            "detail": str(error)[:500],
        },
    }


async def stream_with_resources(
    events: AsyncIterable[dict[str, Any]] | Iterable[dict[str, Any]],
    *,
    service,
    session_id: str,
    run_id: str,
):
    """Reference transport: commit, forward tool result, then notify change."""
    if hasattr(events, "__aiter__"):
        iterator = events
    else:
        async def _iterate():
            for event in events:
                yield event

        iterator = _iterate()

    async for event in iterator:
        publication = None
        failure = None
        if event.get("type") == "tool_result":
            try:
                publication = await persist_tool_result_resources(
                    service,
                    session_id,
                    run_id,
                    event,
                    turn_sequence=event_turn_sequence(event.get("data") or {}),
                )
            except Exception as exc:
                failure = resource_error_event(session_id, run_id, exc)
        yield event
        if publication is not None and publication.changed_resource_ids:
            yield publication.changed_event(session_id, run_id)
        elif failure is not None:
            yield failure
