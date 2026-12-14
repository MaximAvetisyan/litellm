from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

import pytest

from litellm.caching.caching import DualCache
from litellm.integrations.SlackAlerting.slack_alerting import SlackAlerting
from litellm.proxy._types import CallInfo, Litellm_EntityType, WebhookEvent


@pytest.fixture(autouse=True)
def _clear_email_branding(monkeypatch: pytest.MonkeyPatch) -> None:
    for env in ("SMTP_SENDER_LOGO", "EMAIL_LOGO_URL", "EMAIL_SUPPORT_CONTACT"):
        monkeypatch.delenv(env, raising=False)


@dataclass(frozen=True, slots=True)
class _SentEmail:
    receiver_email: str
    subject: str
    html: str
    message_id: str


def _alerts(
    sent: list[_SentEmail],
    alerting: list[str] | None,
    async_http_handler: MagicMock | None = None,
) -> SlackAlerting:
    async def resolve(event: WebhookEvent) -> tuple[str, ...]:
        if event.event_group == Litellm_EntityType.TEAM:
            return ("lead@example.com", "finance@example.com")
        return ("owner@example.com",)

    async def send(
        receiver_email: str | None = None,
        subject: str | None = None,
        html: str | None = None,
        message_id: str | None = None,
    ) -> bool:
        assert receiver_email is not None
        assert subject is not None
        assert html is not None
        assert message_id is not None
        sent.append(_SentEmail(receiver_email, subject, html, message_id))
        return True

    handler = async_http_handler or MagicMock(post=AsyncMock())
    return SlackAlerting(
        alerting=alerting,
        internal_usage_cache=DualCache(),
        budget_email_recipient_resolver=resolve,
        budget_email_sender=send,
        async_http_handler=handler,
    )


def _team_soft_budget() -> CallInfo:
    return CallInfo(
        spend=120.0,
        soft_budget=100.0,
        team_id="team-1",
        team_alias="Team One",
        event_group=Litellm_EntityType.TEAM,
        alert_emails=["lead@example.com", "finance@example.com"],
    )


def _key_soft_budget() -> CallInfo:
    return CallInfo(
        spend=105.0,
        soft_budget=100.0,
        max_budget=200.0,
        token="key-1",
        user_id="owner-1",
        user_email="owner@example.com",
        event_group=Litellm_EntityType.KEY,
    )


@pytest.mark.asyncio
async def test_team_soft_budget_email_goes_to_alert_emails_without_global_alerting() -> None:
    sent: list[_SentEmail] = []
    alerts = _alerts(sent, alerting=None)

    await alerts.send_soft_budget_email(user_info=_team_soft_budget())

    assert [email.receiver_email for email in sent] == ["lead@example.com", "finance@example.com"]
    assert all(email.subject == "LiteLLM: Soft Budget Crossed - Total Soft Budget: $100.0" for email in sent)
    assert all("Team One" in email.html for email in sent)


@pytest.mark.asyncio
async def test_key_soft_budget_email_names_the_budget_spend_and_max_budget() -> None:
    sent: list[_SentEmail] = []
    alerts = _alerts(sent, alerting=["email"])

    await alerts.send_soft_budget_email(user_info=_key_soft_budget())

    assert len(sent) == 1
    assert sent[0].receiver_email == "owner@example.com"
    assert sent[0].subject == "LiteLLM: Soft Budget Crossed - Total Soft Budget: $100.0"
    assert "$105.0" in sent[0].html
    assert "$100.0" in sent[0].html
    assert "$200.0" in sent[0].html


@pytest.mark.asyncio
async def test_soft_budget_email_is_not_sent_below_the_threshold() -> None:
    sent: list[_SentEmail] = []
    alerts = _alerts(sent, alerting=["email"])

    await alerts.send_soft_budget_email(user_info=_key_soft_budget().model_copy(update={"spend": 50.0}))

    assert sent == []


@pytest.mark.asyncio
async def test_soft_budget_email_is_not_sent_for_tag_scopes() -> None:
    sent: list[_SentEmail] = []
    alerts = _alerts(sent, alerting=["email"])
    info = CallInfo(spend=105.0, soft_budget=100.0, tag="team-a", event_group=Litellm_EntityType.TAG)

    await alerts.send_soft_budget_email(user_info=info)

    assert sent == []


@pytest.mark.asyncio
async def test_soft_budget_email_is_sent_once_within_the_alert_ttl() -> None:
    sent: list[_SentEmail] = []
    alerts = _alerts(sent, alerting=["email"])
    info = _key_soft_budget()

    await alerts.send_soft_budget_email(user_info=info)
    await alerts.send_soft_budget_email(user_info=info)

    assert len(sent) == 1


@pytest.mark.asyncio
async def test_soft_budget_email_does_not_repeat_the_chat_destinations() -> None:
    sent: list[_SentEmail] = []
    handler = MagicMock()
    handler.post = AsyncMock()
    alerts = _alerts(sent, alerting=["slack", "webhook", "email"], async_http_handler=handler)

    await alerts.send_soft_budget_email(user_info=_team_soft_budget())

    assert len(sent) == 2
    handler.post.assert_not_called()
