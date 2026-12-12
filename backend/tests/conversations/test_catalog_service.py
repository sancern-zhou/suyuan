import pytest
from fastapi import HTTPException

from app.auth.models import CurrentUser
from app.conversations.schemas import (
    ConversationCatalogRecord,
    ConversationClientChannel,
    ConversationSource,
)
from app.conversations.service import ConversationCatalogService


class FakeRepository:
    def __init__(self, records=()):
        self.records = {row.session_id: row for row in records}

    async def get(self, session_id):
        return self.records.get(session_id)

    async def upsert(self, record):
        self.records[record.session_id] = record
        return record

    async def list_visible(self, *, user_ids, limit, offset, source=None):
        records = list(self.records.values())
        if user_ids is not None:
            records = [row for row in records if row.owner_user_id in user_ids]
        if source is not None:
            records = [row for row in records if row.source == source]
        return records[offset : offset + limit]

    async def delete(self, session_id):
        return self.records.pop(session_id, None) is not None


def row(owner="u1", source=ConversationSource.WEB, read_only=False):
    return ConversationCatalogRecord(
        session_id="s1",
        owner_user_id=owner,
        owner_username=owner,
        owner_display_name=owner,
        source=source,
        mode="assistant",
        title="hello",
        read_only_on_web=read_only,
    )


@pytest.mark.asyncio
async def test_owner_and_admin_can_read_catalog_record():
    service = ConversationCatalogService(FakeRepository([row()]))
    owner = CurrentUser(id="u1", username="u1", display_name="U1")
    admin = CurrentUser(
        id="admin", username="admin", display_name="Admin", is_admin=True
    )

    assert (await service.require_read("s1", owner)).session_id == "s1"
    assert (await service.require_read("s1", admin)).session_id == "s1"


@pytest.mark.asyncio
async def test_other_user_and_missing_session_both_return_404():
    service = ConversationCatalogService(FakeRepository([row()]))
    other = CurrentUser(id="u2", username="u2", display_name="U2")

    for session_id in ("s1", "missing"):
        with pytest.raises(HTTPException) as exc:
            await service.require_read(session_id, other)
        assert exc.value.status_code == 404
        assert exc.value.detail == "session_not_found"


@pytest.mark.asyncio
async def test_company_prefixed_owner_is_visible_to_web_user():
    service = ConversationCatalogService(
        FakeRepository([row(owner="company:u1")])
    )
    owner = CurrentUser(id="u1", username="u1", display_name="U1")

    assert (await service.require_read("s1", owner)).session_id == "s1"


@pytest.mark.asyncio
async def test_company_login_reads_web_owned_record():
    service = ConversationCatalogService(FakeRepository([row()]))
    app_company_user = CurrentUser(
        id="company:u1", username="u1", display_name="U1"
    )

    assert (await service.require_read("s1", app_company_user)).session_id == "s1"


@pytest.mark.asyncio
async def test_app_device_account_stays_isolated_from_company_user():
    service = ConversationCatalogService(
        FakeRepository([row(owner="app:android:demo")])
    )
    web_user = CurrentUser(id="u1", username="u1", display_name="U1")

    with pytest.raises(HTTPException) as exc:
        await service.require_read("s1", web_user)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_list_visible_returns_both_owner_spellings():
    app_side = row(owner="company:u1")
    app_side = app_side.model_copy(update={"session_id": "s2"})
    service = ConversationCatalogService(FakeRepository([row(), app_side]))
    owner = CurrentUser(id="u1", username="u1", display_name="U1")

    assert {item.session_id for item in await service.list_visible(owner, limit=10)} == {
        "s1",
        "s2",
    }


@pytest.mark.asyncio
async def test_social_record_rejects_web_write_with_409():
    service = ConversationCatalogService(
        FakeRepository([row(source=ConversationSource.SOCIAL, read_only=True)])
    )
    owner = CurrentUser(id="u1", username="u1", display_name="U1")

    with pytest.raises(HTTPException) as exc:
        await service.require_write("s1", owner)
    assert exc.value.status_code == 409
    assert exc.value.detail == "social_session_read_only"


@pytest.mark.asyncio
async def test_system_owned_session_is_readable_by_any_authenticated_user():
    service = ConversationCatalogService(FakeRepository([row(owner="system")]))
    other = CurrentUser(id="u2", username="u2", display_name="U2")

    assert (await service.require_read("s1", other)).session_id == "s1"


@pytest.mark.asyncio
async def test_system_owned_session_allows_continue_conversation_for_other_users():
    service = ConversationCatalogService(FakeRepository([row(owner="system")]))
    other = CurrentUser(id="ops-suncereltd", username="suncereltd", display_name="运维")

    written = await service.require_write("s1", other)
    assert written.owner_user_id == "system"


@pytest.mark.asyncio
async def test_system_owned_read_only_record_still_rejects_write():
    service = ConversationCatalogService(
        FakeRepository([row(owner="system", read_only=True)])
    )
    other = CurrentUser(id="u2", username="u2", display_name="U2")

    with pytest.raises(HTTPException) as exc:
        await service.require_write("s1", other)
    assert exc.value.status_code == 409
    assert exc.value.detail == "social_session_read_only"


@pytest.mark.asyncio
async def test_system_owned_session_is_manageable_only_by_owner_or_admin():
    service = ConversationCatalogService(FakeRepository([row(owner="system")]))
    other = CurrentUser(id="u2", username="u2", display_name="U2")
    admin = CurrentUser(
        id="admin", username="admin", display_name="Admin", is_admin=True
    )

    with pytest.raises(HTTPException) as exc:
        await service.require_manage("s1", other)
    assert exc.value.status_code == 404
    assert (await service.require_manage("s1", admin)).session_id == "s1"


@pytest.mark.asyncio
async def test_claim_web_draft_registers_new_session_for_current_user():
    repository = FakeRepository()
    service = ConversationCatalogService(repository)
    owner = CurrentUser(id="u1", username="u1", display_name="U1")

    claimed = await service.claim_web_draft(
        session_id="draft-1",
        user=owner,
        mode="assistant",
    )

    assert claimed.owner_user_id == "u1"
    assert claimed.source == ConversationSource.WEB
    assert claimed.mode == "assistant"


@pytest.mark.asyncio
async def test_claim_web_draft_rejects_session_owned_by_another_user():
    service = ConversationCatalogService(FakeRepository([row()]))
    other = CurrentUser(id="u2", username="u2", display_name="U2")

    with pytest.raises(HTTPException) as exc:
        await service.claim_web_draft(
            session_id="s1",
            user=other,
            mode="assistant",
        )

    assert exc.value.status_code == 404
    assert exc.value.detail == "session_not_found"


@pytest.mark.asyncio
async def test_registration_cannot_reassign_existing_catalog_identity():
    service = ConversationCatalogService(FakeRepository([row()]))

    with pytest.raises(RuntimeError, match="catalog_identity_conflict"):
        await service.register_identity(
            session_id="s1",
            owner_user_id="u2",
            owner_username="u2",
            owner_display_name="U2",
            source=ConversationSource.WEB,
            mode="assistant",
            title="changed",
        )


@pytest.mark.asyncio
async def test_registration_fills_title_for_existing_web_draft():
    draft = row().model_copy(update={"title": None})
    repository = FakeRepository([draft])
    service = ConversationCatalogService(repository)

    registered = await service.register_identity(
        session_id="s1",
        owner_user_id="u1",
        owner_username="u1",
        owner_display_name="U1",
        source=ConversationSource.WEB,
        mode="assistant",
        title="分析附件中的数据",
    )

    assert registered.title == "分析附件中的数据"
    assert (await repository.get("s1")).title == "分析附件中的数据"


@pytest.mark.asyncio
async def test_registration_preserves_existing_catalog_title():
    repository = FakeRepository([row()])
    service = ConversationCatalogService(repository)

    registered = await service.register_identity(
        session_id="s1",
        owner_user_id="u1",
        owner_username="u1",
        owner_display_name="U1",
        source=ConversationSource.WEB,
        mode="assistant",
        title="later question",
    )

    assert registered.title == "hello"
    assert (await repository.get("s1")).title == "hello"


@pytest.mark.asyncio
async def test_ordinary_lists_only_self_while_admin_lists_all():
    second = row(owner="u2")
    second = second.model_copy(update={"session_id": "s2"})
    service = ConversationCatalogService(FakeRepository([row(), second]))
    ordinary = CurrentUser(id="u1", username="u1", display_name="U1")
    admin = CurrentUser(
        id="admin", username="admin", display_name="Admin", is_admin=True
    )

    assert [item.session_id for item in await service.list_visible(ordinary, limit=10)] == [
        "s1"
    ]
    assert {item.session_id for item in await service.list_visible(admin, limit=10)} == {
        "s1",
        "s2",
    }


@pytest.mark.asyncio
async def test_delete_removes_catalog_record_through_service_boundary():
    repository = FakeRepository([row()])
    service = ConversationCatalogService(repository)

    assert await service.delete("s1") is True
    assert await repository.get("s1") is None


@pytest.mark.asyncio
async def test_delete_removes_unified_session_resources_when_configured():
    deleted_resources = []

    class ResourceService:
        async def delete_session_resources(self, session_id):
            deleted_resources.append(session_id)
            return True

    service = ConversationCatalogService(
        FakeRepository([row()]),
        resource_service=ResourceService(),
    )
    assert await service.delete("s1") is True
    assert deleted_resources == ["s1"]


@pytest.mark.asyncio
async def test_register_defaults_to_web_client_channel():
    repository = FakeRepository()
    service = ConversationCatalogService(repository)
    user = CurrentUser(id="u1", username="u1", display_name="U1")

    record = await service.register(
        session_id="s1",
        user=user,
        source=ConversationSource.WEB,
        mode="assistant",
        title="hello",
    )

    assert record.client_channel == ConversationClientChannel.WEB


@pytest.mark.asyncio
async def test_register_persists_explicit_app_client_channel():
    repository = FakeRepository()
    service = ConversationCatalogService(repository)
    user = CurrentUser(id="u1", username="u1", display_name="U1")

    record = await service.register(
        session_id="s1",
        user=user,
        source=ConversationSource.WEB,
        mode="assistant",
        title="hello",
        client_channel=ConversationClientChannel.APP,
    )

    assert record.client_channel == ConversationClientChannel.APP
    assert (await repository.get("s1")).client_channel == ConversationClientChannel.APP


@pytest.mark.asyncio
async def test_register_keeps_existing_client_channel_when_session_is_reused():
    repository = FakeRepository([row()])
    service = ConversationCatalogService(repository)
    user = CurrentUser(id="u1", username="u1", display_name="U1")

    record = await service.register(
        session_id="s1",
        user=user,
        source=ConversationSource.WEB,
        mode="assistant",
        title="renamed",
        client_channel=ConversationClientChannel.APP,
    )

    assert record.client_channel == ConversationClientChannel.WEB
