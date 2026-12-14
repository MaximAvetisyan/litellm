"""
Functions for sending Email Alerts
"""

import html
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Final, TypeAlias

from litellm._logging import verbose_logger
from litellm.integrations.email_templates.email_footer import EMAIL_FOOTER
from litellm.integrations.email_templates.templates import (
    SOFT_BUDGET_ALERT_EMAIL_TEMPLATE,
    TEAM_SOFT_BUDGET_ALERT_EMAIL_TEMPLATE,
)
from litellm.repositories.team_repository import TeamRepository
from litellm.types.integrations.slack_alerting import Litellm_EntityType, WebhookEvent

if TYPE_CHECKING:
    from litellm.proxy.utils import PrismaClient

UserEmailLookup: TypeAlias = Callable[[str | None], Awaitable[str | None]]

# we use this for the email header, please send a test email if you change this. verify it looks good on email
LITELLM_LOGO_URL: Final = "https://litellm-listing.s3.amazonaws.com/litellm_logo.png"
LITELLM_SUPPORT_CONTACT: Final = "support@berri.ai"


def _query_raw_rows(
    client: "PrismaClient", query: str, *args: object
) -> Awaitable[Sequence[Mapping[str, object]] | None]:
    from litellm.proxy.utils import query_raw_rows

    return query_raw_rows(client.db, query, *args)


async def get_all_team_member_emails(team_id: str | None = None) -> tuple[str, ...]:
    verbose_logger.debug("Email Alerting: Getting all team members for team_id=%s", team_id)
    if team_id is None:
        return ()
    from litellm.proxy.proxy_server import prisma_client

    if prisma_client is None:
        raise Exception("Not connected to DB!")

    team_row: Final = await TeamRepository(prisma_client).table.find_unique(
        where={
            "team_id": team_id,
        }
    )

    if team_row is None:
        return ()

    _team_members: Final = team_row.members_with_roles
    verbose_logger.debug(
        "Email Alerting: Got team members for team_id=%s Team Members: %s",
        team_id,
        _team_members,
    )
    _team_member_user_ids: Final[list[str]] = []
    for member in _team_members:
        if member and isinstance(member, dict):
            _user_id = member.get("user_id")
            if _user_id and isinstance(_user_id, str):
                _team_member_user_ids.append(_user_id)

    sql_query: Final = """
        SELECT user_email
        FROM "LiteLLM_UserTable"
        WHERE user_id = ANY($1::TEXT[]);
    """

    _result: Final = await _query_raw_rows(prisma_client, sql_query, _team_member_user_ids)

    verbose_logger.debug("Email Alerting: Got all Emails for team, emails=%s", _result)

    if _result is None:
        return ()

    return tuple(email for user in _result if isinstance(email := user.get("user_email"), str) and email)


async def _lookup_user_email(user_id: str | None) -> str | None:
    if user_id is None:
        return None
    from litellm.proxy.proxy_server import prisma_client

    if prisma_client is None:
        return None
    from litellm.repositories.user_repository import UserRepository

    user_row: Final = await UserRepository(prisma_client).table.find_unique(where={"user_id": user_id})
    return user_row.user_email if user_row is not None else None


async def budget_email_recipients(
    webhook_event: WebhookEvent,
    *,
    user_email_lookup: UserEmailLookup = _lookup_user_email,
) -> tuple[str, ...]:
    """Team soft budget alerts go to the configured alert emails.

    Other team budget alerts go to every member with an email, and every other
    budget alert goes to the owner.
    """
    if webhook_event.event_group == Litellm_EntityType.TEAM:
        if webhook_event.event == "soft_budget_crossed":
            return tuple(dict.fromkeys(email.strip() for email in webhook_event.alert_emails or () if email.strip()))
        return await get_all_team_member_emails(webhook_event.team_id)
    if webhook_event.user_email:
        return (webhook_event.user_email,)
    email: Final = await user_email_lookup(webhook_event.user_id)
    return (email,) if email else ()


def render_budget_email(webhook_event: WebhookEvent) -> tuple[str, str]:
    """Returns the (subject, html) of a budget alert email."""
    if webhook_event.event == "soft_budget_crossed":
        return _render_soft_budget_email(webhook_event)
    configured_logo: Final = os.getenv("SMTP_SENDER_LOGO", os.getenv("EMAIL_LOGO_URL"))
    configured_support: Final = os.getenv("EMAIL_SUPPORT_CONTACT")
    email_logo_url: Final = LITELLM_LOGO_URL if configured_logo is None else configured_logo
    email_support_contact: Final = LITELLM_SUPPORT_CONTACT if configured_support is None else configured_support
    max_budget: Final = webhook_event.max_budget
    if webhook_event.event_group == Litellm_EntityType.TEAM:
        team_alias: Final = webhook_event.team_alias
        return (
            f"LiteLLM {webhook_event.event_message} for Team {team_alias}",
            f"""
    <img src="{email_logo_url}" alt="LiteLLM Logo" width="150" height="50" /> <br/><br/><br/>

    Budget Crossed for Team <b> {team_alias} </b> <br/> <br/>

    Your Teams LLM API usage has crossed it's <b> budget of ${max_budget} </b>, current spend is <b>${webhook_event.spend}</b><br /> <br />

    API requests will be rejected until either (a) you increase your budget or (b) your budget gets reset <br /> <br />

    If you have any questions, please send an email to {email_support_contact} <br /> <br />

    Best, <br />
    The LiteLLM team <br />
    """,
        )
    if webhook_event.event != "budget_crossed":
        return f"LiteLLM: {webhook_event.event_message}", "Alert from LiteLLM Server"
    return (
        f"LiteLLM: {webhook_event.event_message}",
        f"""
            <img src="{email_logo_url}" alt="LiteLLM Logo" width="150" height="50" />

            <p> Hi {webhook_event.user_id}, <br/>

            Your LLM API usage this month has reached your account's <b> monthly budget of ${max_budget} </b> <br /> <br />

            API requests will be rejected until either (a) you increase your monthly budget or (b) your monthly usage resets at the beginning of the next calendar month. <br /> <br />

            If you have any questions, please send an email to {email_support_contact} <br /> <br />

            Best, <br />
            The LiteLLM team <br />
            """,
    )


def _render_soft_budget_email(webhook_event: WebhookEvent) -> tuple[str, str]:
    configured_logo: Final = os.getenv("SMTP_SENDER_LOGO", os.getenv("EMAIL_LOGO_URL"))
    configured_support: Final = os.getenv("EMAIL_SUPPORT_CONTACT")
    email_logo_url: Final = LITELLM_LOGO_URL if configured_logo is None else configured_logo
    email_support_contact: Final = LITELLM_SUPPORT_CONTACT if configured_support is None else configured_support
    soft_budget: Final = f"${webhook_event.soft_budget}" if webhook_event.soft_budget is not None else "N/A"
    spend: Final = f"${webhook_event.spend}"
    max_budget_info: Final = (
        f"<b>Maximum Budget:</b> ${webhook_event.max_budget} <br />" if webhook_event.max_budget is not None else ""
    )
    base_url: Final = os.getenv("PROXY_BASE_URL", "http://0.0.0.0:4000")
    subject: Final = f"LiteLLM: Soft Budget Crossed - Total Soft Budget: {soft_budget}"
    if webhook_event.event_group == Litellm_EntityType.TEAM:
        return subject, TEAM_SOFT_BUDGET_ALERT_EMAIL_TEMPLATE.format(
            email_logo_url=email_logo_url,
            team_alias=html.escape(webhook_event.team_alias or "Team"),
            soft_budget=soft_budget,
            spend=spend,
            max_budget_info=max_budget_info,
            base_url=base_url,
            email_support_contact=email_support_contact,
            email_footer=EMAIL_FOOTER,
        )
    return subject, SOFT_BUDGET_ALERT_EMAIL_TEMPLATE.format(
        email_logo_url=email_logo_url,
        recipient_email=html.escape(webhook_event.user_email or ""),
        soft_budget=soft_budget,
        spend=spend,
        max_budget_info=max_budget_info,
        base_url=base_url,
        email_support_contact=email_support_contact,
        email_footer=EMAIL_FOOTER,
    )
