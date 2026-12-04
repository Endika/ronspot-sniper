import datetime as dt
import json
import stat
from pathlib import Path

import pytest

from ronspot_sniper.config import Settings, load_cookies, save_cookies


def storage_state(tmp_path: Path, **ronspot: str) -> Path:
    path = tmp_path / "session.json"
    cookies = [{"name": k, "value": v, "domain": "my.ronspot.ie"} for k, v in ronspot.items()]
    cookies.append({"name": "_GRECAPTCHA", "value": "g", "domain": "www.google.com"})
    path.write_text(json.dumps({"cookies": cookies, "origins": []}))
    path.chmod(0o600)
    return path


def test_a_rotated_session_replaces_the_old_one_and_keeps_the_rest(tmp_path):
    """Without this every tick replays the seeded cookie, and Ronspot drops it in a day."""
    path = storage_state(tmp_path, ci_session="old", csrf_cookie="c")

    assert save_cookies(path, {"ci_session": "new", "csrf_cookie": "c"})

    assert load_cookies(path) == {"ci_session": "new", "csrf_cookie": "c"}
    raw = json.loads(path.read_text())
    assert raw["origins"] == [] and any(c["name"] == "_GRECAPTCHA" for c in raw["cookies"])
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_an_unchanged_session_is_not_rewritten(tmp_path):
    path = storage_state(tmp_path, ci_session="same")
    before = path.stat().st_mtime_ns

    assert not save_cookies(path, {"ci_session": "same"})
    assert path.stat().st_mtime_ns == before


def test_only_the_cookies_the_seed_had_are_updated(tmp_path):
    path = storage_state(tmp_path, ci_session="old")

    save_cookies(path, {"ci_session": "new", "stray": "x"})

    assert load_cookies(path) == {"ci_session": "new"}


MINIMAL = """
[ronspot]
guid = "g-1"
zone_id = 7
"""


def load(tmp_path: Path, text: str) -> Settings:
    path = tmp_path / "config.toml"
    path.write_text(text)
    return Settings.load(path)


def test_a_minimal_file_gets_every_default(tmp_path):
    settings = load(tmp_path, MINIMAL)

    assert settings.sniper.weekdays == frozenset({1, 3})
    assert settings.sniper.horizon_days == 14
    assert settings.sniper.resync_seconds == 1800
    assert settings.sniper.confirm_tries == 8
    assert settings.sniper.confirm_gap == 1.5
    assert settings.gateway.guid == "g-1"
    assert settings.gateway.zone_id == 7
    assert settings.gateway.base_url == "https://my.ronspot.ie"
    assert settings.gateway.vehicle_type_id == 2
    assert settings.gateway.vehicle_fuel_id == 2
    assert settings.gateway.session_path == tmp_path / "session.json"
    assert settings.state_path == tmp_path / "state.json"
    assert settings.give_up_at == dt.time(9, 30)
    assert settings.local_tz == "Europe/Madrid"
    assert (settings.notify_kind, settings.notify_options) == ("console", {})


def test_every_value_in_the_file_overrides_its_default(tmp_path):
    settings = load(
        tmp_path,
        """
[ronspot]
guid = "g-2"
zone_id = "9"
base_url = "https://example.test"
vehicle_type_id = 3
vehicle_fuel_id = 4

[sniper]
weekdays = [0, 4]
horizon_days = "10"
resync_minutes = 5
confirm_tries = 2
confirm_gap = 0.25
giveup_time = "08:15"
local_tz = "Europe/Dublin"

[paths]
session = "/data/s.json"
state = "/data/st.json"
""",
    )

    assert settings.sniper.weekdays == frozenset({0, 4})
    assert settings.sniper.horizon_days == 10
    assert settings.sniper.resync_seconds == 300
    assert settings.sniper.confirm_tries == 2
    assert settings.sniper.confirm_gap == 0.25
    assert settings.gateway.zone_id == 9
    assert settings.gateway.base_url == "https://example.test"
    assert settings.gateway.vehicle_type_id == 3
    assert settings.gateway.vehicle_fuel_id == 4
    assert settings.gateway.session_path == Path("/data/s.json")
    assert settings.state_path == Path("/data/st.json")
    assert settings.give_up_at == dt.time(8, 15)
    assert settings.local_tz == "Europe/Dublin"


def test_paths_expand_the_home_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", "/home/someone")

    settings = load(tmp_path, MINIMAL + '[paths]\nsession = "~/s.json"\nstate = "~/st.json"\n')

    assert settings.gateway.session_path == Path("/home/someone/s.json")
    assert settings.state_path == Path("/home/someone/st.json")


@pytest.mark.parametrize("value", ['""', "false"])
def test_an_empty_giveup_time_disables_the_cutoff(tmp_path, value):
    assert load(tmp_path, MINIMAL + f"[sniper]\ngiveup_time = {value}\n").give_up_at is None


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        (
            '[notify]\nkind = "discord"\n[notify.discord]\nwebhook = "w"\n',
            ("discord", {"webhook": "w"}),
        ),
        (
            '[notify]\nkind = "slack"\n[notify.slack]\ntoken = "t"\nchannel = 5\n',
            ("slack", {"token": "t", "channel": "5"}),
        ),
        ("[notify]\n", ("console", {})),
        ('[notify]\nkind = "slack"\n', ("slack", {})),
        ('[slack]\ntoken = "t"\nchannel = "c"\n', ("slack", {"token": "t", "channel": "c"})),
        ('[slack]\ntoken = ""\n', ("console", {})),
    ],
)
def test_the_notifier_is_picked_from_its_section_or_the_legacy_slack_block(
    tmp_path, block, expected
):
    settings = load(tmp_path, MINIMAL + block)

    assert (settings.notify_kind, settings.notify_options) == expected


def test_cookies_can_come_as_a_bare_list(tmp_path):
    path = tmp_path / "session.json"
    path.write_text(json.dumps([{"name": "a", "value": "1", "domain": "my.ronspot.ie"}]))

    assert load_cookies(path) == {"a": "1"}
    assert save_cookies(path, {"a": "2"})
    assert load_cookies(path) == {"a": "2"}


def test_a_cookie_without_a_domain_is_not_ronspots(tmp_path):
    path = tmp_path / "session.json"
    path.write_text(json.dumps([{"name": "a", "value": "1"}]))

    assert load_cookies(path) == {}
    assert not save_cookies(path, {"a": "2"})


def test_a_state_object_without_cookies_is_not_read_as_a_cookie_list(tmp_path):
    path = tmp_path / "session.json"
    path.write_text(json.dumps({"origins": []}))

    with pytest.raises(AttributeError):
        load_cookies(path)


def test_the_new_session_is_staged_next_to_the_old_one(tmp_path, monkeypatch):
    path = storage_state(tmp_path, ci_session="old")
    staged: list[str] = []
    real_dump = json.dump

    def spy(obj, stream, **kwargs):
        staged.extend(p.name for p in tmp_path.iterdir() if p.name.startswith(".session-"))
        real_dump(obj, stream, **kwargs)

    monkeypatch.setattr(json, "dump", spy)

    save_cookies(path, {"ci_session": "new"})

    assert len(staged) == 1
    assert [p.name for p in tmp_path.iterdir()] == ["session.json"]


def test_a_failed_write_leaves_the_old_session_and_no_debris(tmp_path, monkeypatch):
    path = storage_state(tmp_path, ci_session="old")
    before = path.read_text()

    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(json, "dump", broken)

    with pytest.raises(OSError, match="disk full"):
        save_cookies(path, {"ci_session": "new"})

    assert path.read_text() == before
    assert [p.name for p in tmp_path.iterdir()] == ["session.json"]


def test_a_failure_after_the_swap_is_not_masked_by_the_cleanup(tmp_path, monkeypatch):
    path = storage_state(tmp_path, ci_session="old")

    def broken(*_args, **_kwargs):
        raise OSError("chmod refused")

    monkeypatch.setattr(Path, "chmod", broken)

    with pytest.raises(OSError, match="chmod refused"):
        save_cookies(path, {"ci_session": "new"})
