from types import SimpleNamespace
from typing import Final
from unittest.mock import AsyncMock

import pytest

from litellm.integrations.email_alerting import budget_email_recipients, get_all_team_member_emails, render_budget_email
from litellm.proxy import proxy_server
from litellm.proxy._types import CallInfo, Litellm_EntityType, WebhookEvent


@pytest.mark.asyncio
async def test_team_member_emails_are_the_set_emails_of_the_members_with_a_user_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team: Final = SimpleNamespace(
        members_with_roles=[{"user_id": "u-1", "role": "admin"}, {"role": "user"}, {"user_id": "u-2", "role": "user"}]
    )
    query_raw: Final = AsyncMock(
        return_value=[{"user_email": "a@example.com"}, {"user_email": None}, {}, {"user_email": "b@example.com"}]
    )
    prisma_client: Final = SimpleNamespace(
        db=SimpleNamespace(
            litellm_teamtable=SimpleNamespace(find_unique=AsyncMock(return_value=team)),
            query_raw=query_raw,
        )
    )
    monkeypatch.setattr(proxy_server, "prisma_client", prisma_client)

    emails: Final = await get_all_team_member_emails("team-1")

    assert emails == ("a@example.com", "b@example.com")
    assert query_raw.await_args is not None
    assert query_raw.await_args.args[1] == ["u-1", "u-2"]


@pytest.mark.parametrize("event", ["threshold_crossed", "budget_crossed"])
def test_team_budget_emails_name_the_team_spend_and_budget_at_every_stage(event: str) -> None:
    team: Final = CallInfo(team_alias="eng", spend=0.9, max_budget=1.0, event_group=Litellm_EntityType.TEAM)
    subject, html = render_budget_email(WebhookEvent(**team.model_dump(), event=event, event_message="Team Budget"))
    assert subject == "LiteLLM Team Budget for Team eng"
    assert all(detail in html for detail in ("<b> eng </b>", "budget of $1.0", "<b>$0.9</b>"))


def _soft_budget_event(**overrides: object) -> WebhookEvent:
    fields: dict[str, object] = {
        "event": "soft_budget_crossed",
        "event_message": "Soft Budget Crossed",
        "spend": 105.0,
        "soft_budget": 100.0,
        "max_budget": 200.0,
        "event_group": Litellm_EntityType.KEY,
    }
    fields.update(overrides)
    return WebhookEvent.model_validate(fields)


@pytest.mark.asyncio
async def test_team_soft_budget_email_recipients_are_the_configured_alert_emails() -> None:
    event = _soft_budget_event(
        event_group=Litellm_EntityType.TEAM,
        team_id="team-1",
        team_alias="Team One",
        alert_emails=["lead@example.com", "finance@example.com", "lead@example.com"],
    )

    assert await budget_email_recipients(event) == ("lead@example.com", "finance@example.com")


@pytest.mark.asyncio
async def test_key_soft_budget_email_recipient_is_the_owner_email() -> None:
    event = _soft_budget_event(token="key-1", user_id="owner-1", user_email="owner@example.com")

    assert await budget_email_recipients(event) == ("owner@example.com",)


@pytest.mark.asyncio
async def test_soft_budget_email_recipient_looks_up_the_owner_when_the_event_has_no_email() -> None:
    looked_up: list[str | None] = []

    async def lookup(user_id: str | None) -> str | None:
        looked_up.append(user_id)
        return "owner@example.com"

    event = _soft_budget_event(token="key-1", user_id="owner-1", user_email=None)

    assert await budget_email_recipients(event, user_email_lookup=lookup) == ("owner@example.com",)
    assert looked_up == ["owner-1"]


@pytest.mark.asyncio
async def test_soft_budget_email_recipient_is_empty_when_no_email_is_known() -> None:
    async def lookup(user_id: str | None) -> str | None:
        return None

    event = _soft_budget_event(token="key-1", user_id="owner-1", user_email=None)

    assert await budget_email_recipients(event, user_email_lookup=lookup) == ()


def test_render_soft_budget_email_names_the_budget_spend_and_max_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SMTP_SENDER_LOGO", raising=False)
    monkeypatch.delenv("EMAIL_LOGO_URL", raising=False)
    monkeypatch.delenv("EMAIL_SUPPORT_CONTACT", raising=False)
    event = _soft_budget_event(
        token="key-1",
        user_id="owner-1",
        user_email="owner@example.com",
        spend=105.0,
        soft_budget=100.0,
        max_budget=200.0,
    )

    subject, body = render_budget_email(event)

    assert subject == "LiteLLM: Soft Budget Crossed - Total Soft Budget: $100.0"
    assert "$100.0" in body
    assert "$105.0" in body
    assert "$200.0" in body
    assert "API key" in body
    assert "Alert from LiteLLM Server" not in body


def test_render_team_soft_budget_email_names_the_team(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMTP_SENDER_LOGO", raising=False)
    monkeypatch.delenv("EMAIL_LOGO_URL", raising=False)
    monkeypatch.delenv("EMAIL_SUPPORT_CONTACT", raising=False)
    event = _soft_budget_event(
        event_group=Litellm_EntityType.TEAM,
        team_id="team-1",
        team_alias="Team One",
        alert_emails=["lead@example.com"],
    )

    subject, body = render_budget_email(event)

    assert subject == "LiteLLM: Soft Budget Crossed - Total Soft Budget: $100.0"
    assert "Team One" in body
    assert "team has crossed" in body
    assert "API key" not in body


def test_render_soft_budget_email_escapes_the_team_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMTP_SENDER_LOGO", raising=False)
    monkeypatch.delenv("EMAIL_LOGO_URL", raising=False)
    monkeypatch.delenv("EMAIL_SUPPORT_CONTACT", raising=False)
    event = _soft_budget_event(
        event_group=Litellm_EntityType.TEAM,
        team_id="team-1",
        team_alias="<script>alert(1)</script>",
        alert_emails=["lead@example.com"],
    )

    _, body = render_budget_email(event)

    assert "<script>" not in body
    assert "&lt;script&gt;" in body
