"""Stable contracts for the cross-source conversation catalog."""

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class ConversationSource(str, Enum):
    WEB = "web"
    KNOWLEDGE_QA = "knowledge_qa"
    SOCIAL = "social"


class ConversationClientChannel(str, Enum):
    """Originating client for conversations stored in the shared DB catalog.

    ``source`` describes the storage/ownership model, while ``client_channel``
    records whether the conversation was created from Web or the Android App.
    App and Web share the same Web source, so this is the only persisted signal
    that lets the history list distinguish them.
    """

    WEB = "web"
    APP = "app"


class ConversationCatalogRecord(BaseModel):
    session_id: str
    owner_user_id: str
    owner_username: str
    owner_display_name: str
    source: ConversationSource
    client_channel: ConversationClientChannel = ConversationClientChannel.WEB
    mode: str | None = None
    title: str | None = None
    read_only_on_web: bool = False
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
