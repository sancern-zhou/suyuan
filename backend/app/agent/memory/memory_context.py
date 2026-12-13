"""注入对话的记忆上下文：常驻记忆 MEMORY.md + 已整理事实索引。"""

from __future__ import annotations

import structlog

from app.agent.memory.memory_store import MemoryStore

logger = structlog.get_logger(__name__)


def build_memory_context(memory_store: MemoryStore, query: str) -> str:
    """Build resident memory and curated facts for every mode.

    The store determines scope: shared inside a mode, or isolated per user
    (see MemoryScope). The consolidator promotes durable candidates into the
    scope's facts layer (facts/*.md), so its index is injected alongside
    MEMORY.md — without this the promoted facts would be written but never
    shown to the model.
    """
    sections = []

    memory_context = memory_store.get_memory_context()
    if memory_context and memory_context.strip():
        sections.append(memory_context.strip())

    try:
        from app.agent.memory.curated_facts import CuratedFactStore

        curated_index = CuratedFactStore(memory_store.workspace).index(query=query)
    except Exception as e:
        logger.warning("curated_facts_index_failed", error=str(e))
        curated_index = ""
    if curated_index:
        sections.append(curated_index)

    return "\n\n".join(sections)
