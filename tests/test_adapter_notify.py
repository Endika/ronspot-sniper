import tomllib
from typing import Any

import pytest
import requests

from ronspot_sniper.adapters.notify import (
    ADAPTERS,
    Console,
    Discord,
    Slack,
    UnknownNotifier,
    build,
)
from ronspot_sniper.config import _notify
from ronspot_sniper.ports import Notifier


class FakeHTTP:
    """A fake `requests.Session`: notes what it is sent, returns what it was told to."""

    def __init__(
        self,
        status: int = 200,
        payload: dict[str, Any] | None = None,
        boom: Exception | None = None,
    ) -> None:
        self.status_code = status
        self._payload = payload if payload is not None else {"ok": True}
        self._boom = boom
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> "FakeHTTP":
        if self._boom is not None:
            raise self._boom
        self.posts.append((url, kwargs.get("json", {})))
        self.calls.append({"url": url, **kwargs})
        return self

    def json(self) -> dict[str, Any]:
        return self._payload


ADAPTERS_BY_CLASS = {"discord": Discord, "slack": Slack}


def test_every_adapter_satisfies_the_port():
    for name, factory in ADAPTERS.items():
        made = factory({"token": "t", "channel": "c", "webhook": "https://x/y"})
        assert isinstance(made, Notifier), name


def test_discord_posts_the_text_to_the_webhook_with_a_timeout():
    http = FakeHTTP()
    discord = Discord("https://discord.com/api/webhooks/abc", session=http)

    assert discord.send("spot booked")
    assert http.calls == [
        {
            "url": "https://discord.com/api/webhooks/abc",
            "json": {"content": "spot booked"},
            "timeout": 15,
        }
    ]


@pytest.mark.parametrize(("status", "accepted"), [(204, True), (399, True), (400, False)])
def test_discord_judges_the_alert_by_the_status_code(status, accepted, caplog):
    sent = Discord("https://x/y", session=FakeHTTP(status=status)).send("hi")

    assert sent is accepted
    assert caplog.messages == ([] if accepted else [f"Discord answered {status}"])


def test_discord_reports_a_network_failure_instead_of_raising(caplog):
    boom = requests.ConnectionError("no route")

    assert not Discord("https://x/y", session=FakeHTTP(boom=boom)).send("hi")
    assert caplog.messages == ["Discord did not accept the alert: no route"]


def test_slack_posts_with_its_token_channel_and_a_timeout():
    http = FakeHTTP()

    assert Slack("xoxb-1", "C1", session=http).send("hi")

    assert http.calls == [
        {
            "url": "https://slack.com/api/chat.postMessage",
            "headers": {"Authorization": "Bearer xoxb-1"},
            "json": {"channel": "C1", "text": "hi"},
            "timeout": 15,
        }
    ]


def test_slack_reads_the_ok_field_not_just_the_status(caplog):
    good = Slack("t", "c", session=FakeHTTP(payload={"ok": True}))
    bad = Slack("t", "c", session=FakeHTTP(payload={"ok": False, "error": "channel_not_found"}))

    assert good.send("hi")
    assert not bad.send("hi")
    assert caplog.messages == ["Slack answered an error: channel_not_found"]


@pytest.mark.parametrize("boom", [requests.ConnectionError("no route"), ValueError("not json")])
def test_slack_reports_a_failed_call_instead_of_raising(boom, caplog):
    assert not Slack("t", "c", session=FakeHTTP(boom=boom)).send("hi")
    assert caplog.messages == [f"Slack did not accept the alert: {boom}"]


@pytest.mark.parametrize(
    ("kind", "options"),
    [
        ("discord", {"webhook": "https://x/y"}),
        ("slack", {"token": "t", "channel": "c"}),
    ],
)
def test_a_complete_section_builds_its_own_adapter(kind, options):
    assert isinstance(build(kind, options), ADAPTERS_BY_CLASS[kind])


def test_the_adapters_built_from_options_post_with_those_options(monkeypatch):
    http = FakeHTTP()
    monkeypatch.setattr(requests, "Session", lambda: http)

    build("slack", {"token": "xoxb-1", "channel": "C1"}).send("a")
    build("discord", {"webhook": "https://x/y"}).send("b")

    assert [c["url"] for c in http.calls] == [
        "https://slack.com/api/chat.postMessage",
        "https://x/y",
    ]
    assert http.calls[0]["headers"] == {"Authorization": "Bearer xoxb-1"}
    assert http.calls[0]["json"] == {"channel": "C1", "text": "a"}


@pytest.mark.parametrize(
    ("kind", "options"),
    [("slack", {"token": "t"}), ("slack", {"channel": "c"}), ("discord", {})],
)
def test_an_incomplete_section_falls_back_to_the_console(kind, options):
    assert isinstance(build(kind, options), Console)


def test_an_unknown_adapter_says_which_ones_exist():
    with pytest.raises(UnknownNotifier) as caught:
        build("telegram", {})

    assert str(caught.value) == "'telegram' does not exist; available: console, discord, slack"


def test_an_adapter_without_its_options_falls_back_to_the_console():
    """A misconfigured notifier must never stop you getting the spot."""
    assert isinstance(build("slack", {}), Console)
    assert isinstance(build("discord", {"webhook": ""}), Console)


def test_the_console_adapter_prints(capsys):
    assert build("console", {}).send("hello")
    assert "hello" in capsys.readouterr().out


def test_the_config_picks_the_adapter_and_its_own_section():
    raw = tomllib.loads("""
        [notify]
        kind = "discord"
        [notify.discord]
        webhook = "https://discord.com/api/webhooks/abc"
        [notify.slack]
        token = "not-this-one"
    """)

    assert _notify(raw) == ("discord", {"webhook": "https://discord.com/api/webhooks/abc"})


def test_an_old_config_with_only_a_slack_section_still_works():
    raw = tomllib.loads('[slack]\ntoken = "xoxb-x"\nchannel = "C123"')

    assert _notify(raw) == ("slack", {"token": "xoxb-x", "channel": "C123"})


def test_no_notify_section_at_all_means_console():
    assert _notify({}) == ("console", {})
