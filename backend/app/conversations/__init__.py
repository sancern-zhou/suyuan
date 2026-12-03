"""Cross-source conversation ownership API."""

from .dependencies import get_conversation_catalog
from .schemas import (
    ConversationCatalogRecord,
    ConversationClientChannel,
    ConversationSource,
)
from .service import ConversationCatalogService

__all__ = [
    "ConversationCatalogRecord",
    "ConversationCatalogService",
    "ConversationClientChannel",
    "ConversationSource",
    "get_conversation_catalog",
]
