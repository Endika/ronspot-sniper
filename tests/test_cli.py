import datetime as dt
import importlib
import json
import logging
import time
from pathlib import Path
from typing import Any

import pytest

from ronspot_sniper.application import TickReport
from ronspot_sniper.cli.main import RONSPOT_TZ, bail, build_parser, print_report
from ronspot_sniper.config import DEFAULT_CONFIG
from ronspot_sniper.domain import Booking


def test_backoff_and_outages_stay_out_of_the_log(capsys):
    """Both happen every minute; printing them would fill a log meant to stay empty."""
    for stopped in ("backoff", "no network"):
        print_report(TickReport(stopped=stopped), dry_run=False)

    assert capsys.readouterr().out == ""


def test_a_real_stop_is_printed(capsys):
    print_report(TickReport(stopped="session expired"), dry_run=False)

    assert capsys.readouterr().out == "stopped: session expired\n"


@pytest.mark.parametrize(("dry_run", "verb"), [(False, "booked"), (True, "would book")])
def test_a_booking_is_printed_with_its_bay_and_whether_it_was_real(capsys, dry_run, verb):
    booked = [Booking(dt.date(2026, 10, 6), 1, "11 Level 3"), Booking(dt.date(2026, 10, 8), 1, "")]

    print_report(TickReport(booked=booked), dry_run)

    assert capsys.readouterr().out == (
        f"{verb}: Tuesday 06/10 — 11 Level 3\n{verb}: Thursday 08/10 — no number\n"
    )


def test_a_failed_day_is_printed_with_its_reason(capsys):
    print_report(TickReport(failed=[(dt.date(2026, 10, 6), "no room")]), dry_run=False)

    assert capsys.readouterr().out == "failed: Tuesday 06/10 — no room\n"


def test_the_day_is_ronspots_not_the_machines():
    """Ronspot runs on Dublin time; using the local date shifts the window by a day
    between midnight and 1am in Madrid."""
    assert str(RONSPOT_TZ) == "Europe/Dublin"


def test_the_cutoff_clock_is_configurable():
    from ronspot_sniper.config import Settings

    assert "local_tz" in Settings.__dataclass_fields__


def test_bail_writes_one_sentence_to_stderr_and_returns_two(capsys):
    code = bail("no config at /x", "run this instead")

    err = capsys.readouterr().err
    assert code == 2
    assert "no config at /x" in err and "run this instead" in err
    assert "Traceback" not in err


def test_every_documented_flag_actually_exists():
    """`--report` once shipped uncabled, and the summary tests never noticed."""
    for flag in ("--dry-run", "--status", "--report", "--verbose"):
        assert build_parser().parse_args([flag]) is not None
    assert build_parser().parse_args(["--config", "/x"]).config.name == "x"


def test_a_missing_config_says_what_to_do_instead_of_a_traceback(tmp_path, capsys):
    from ronspot_sniper.cli import main

    code = main(["--config", str(tmp_path / "missing.toml"), "--status"])

    err = capsys.readouterr().err
    assert code == 2
    assert "no config" in err and "capture.mjs" in err and "Traceback" not in err


def test_a_missing_cookie_says_how_to_get_one(tmp_path, capsys):
    from ronspot_sniper.cli import main

    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[ronspot]\nguid = "x"\nzone_id = 1\n'
        f'[paths]\nsession = "{tmp_path / "missing.json"}"\nstate = "{tmp_path / "s.json"}"\n'
    )

    code = main(["--config", str(cfg), "--status"])

    err = capsys.readouterr().err
    assert code == 2 and "session cookie" in err and "capture.mjs" in err


def test_a_broken_config_points_at_the_example(tmp_path, capsys):
    from ronspot_sniper.cli import main

    cfg = tmp_path / "config.toml"
    cfg.write_text("this is not toml [[[")

    assert main(["--config", str(cfg), "--status"]) == 2
    assert "config.example.toml" in capsys.readouterr().err


def test_an_unknown_notifier_is_a_message_not_a_crash(tmp_path, capsys):
    from ronspot_sniper.cli import main

    session = tmp_path / "session.json"
    session.write_text(
        '{"cookies": [{"name": "ci_session", "value": "x", "domain": "ronspot.ie"}]}'
    )
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[ronspot]\nguid = "x"\nzone_id = 1\n'
        '[notify]\nkind = "telegramme"\n'
        f'[paths]\nsession = "{session}"\nstate = "{tmp_path / "s.json"}"\n'
    )

    assert main(["--config", str(cfg), "--dry-run"]) == 2
    assert "telegramme" in capsys.readouterr().err


def test_a_tick_leaves_the_rotated_session_on_disk(tmp_path, monkeypatch):
    import importlib

    from ronspot_sniper.adapters.ronspot import RonspotGateway
    from ronspot_sniper.cli import main
    from ronspot_sniper.config import load_cookies
    from tests.fakes import FakeTransport

    session = tmp_path / "session.json"
    session.write_text(
        '{"cookies": [{"name": "ci_session", "value": "old", "domain": "my.ronspot.ie"}]}'
    )
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[ronspot]\nguid = "x"\nzone_id = 1\n'
        f'[paths]\nsession = "{session}"\nstate = "{tmp_path / "s.json"}"\n'
    )
    gateway = RonspotGateway(
        {"ci_session": "old"}, "x", 1, transport=FakeTransport(rotate_session_to="new")
    )
    cli = importlib.import_module("ronspot_sniper.cli.main")
    monkeypatch.setattr(cli, "build_gateway", lambda _: gateway)

    main(["--config", str(cfg), "--dry-run"])

    assert load_cookies(session) == {"ci_session": "new"}


NOW = dt.datetime(2026, 10, 5, 9, 0, tzinfo=dt.UTC)
"""Monday 10:00 in Dublin, 11:00 in Madrid, 09:00 in UTC."""


class Frozen(dt.datetime):
    moment = NOW

    @classmethod
    def now(cls, tz: dt.tzinfo | None = None) -> "Frozen":
        return cls.moment.astimezone(tz)  # type: ignore[return-value]


class Run:
    """A whole `main()` against the captured portal, with the clock and the notifier fixed."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        config_extra: str = "",
        now: dt.datetime = NOW,
        **transport: Any,
    ) -> None:
        import types

        from ronspot_sniper.adapters.ronspot import RonspotGateway

        cli_module = importlib.import_module("ronspot_sniper.cli.main")
        from tests.fakes import FakeNotifier, FakeTransport

        self.cli = cli_module
        self.session = tmp_path / "session.json"
        self.session.write_text(
            '{"cookies": [{"name": "ci_session", "value": "old", "domain": "my.ronspot.ie"}]}'
        )
        self.state = tmp_path / "state.json"
        self.config = tmp_path / "config.toml"
        self.config.write_text(
            '[ronspot]\nguid = "g"\nzone_id = 7\nbase_url = "https://x.test"\n'
            "vehicle_type_id = 3\nvehicle_fuel_id = 4\n"
            f'[paths]\nsession = "{self.session}"\nstate = "{self.state}"\n' + config_extra
        )
        self.notifier = FakeNotifier()
        self.transport = FakeTransport(weeks={"2026-10-05": "week_open.json"}, **transport)
        self.gateway = RonspotGateway(
            {"ci_session": "old"}, "g", 7, transport=self.transport, sleep=lambda _: None
        )
        monkeypatch.setattr(cli_module, "build_gateway", lambda _: self.gateway)
        monkeypatch.setattr(cli_module, "build_notifier", lambda _kind, _options: self.notifier)
        monkeypatch.setattr(cli_module, "dt", types.SimpleNamespace(datetime=Frozen))
        monkeypatch.setattr(Frozen, "moment", now)

    def main(self, *flags: str) -> int:
        return int(self.cli.main(["--config", str(self.config), *flags]))


def test_status_reports_the_whole_window_without_claiming_anything(tmp_path, monkeypatch, capsys):
    run = Run(tmp_path, monkeypatch, bookable={"2026-10-06"})

    assert run.main("--status") == 0

    assert capsys.readouterr().out == (
        ":car: ronspot-sniper report\n"
        "Already yours: none\n"
        "Still missing: Tuesday 06/10, Thursday 08/10, Tuesday 13/10, Thursday 15/10\n"
    )
    assert run.transport.paths().count("/member/Claim_release") == 3
    assert not any(p.endswith("claimSpot") for p in run.transport.paths())
    assert run.notifier.messages == []
    assert not run.state.exists()


def test_status_keeps_the_session_the_portal_rotated(tmp_path, monkeypatch):
    from ronspot_sniper.config import load_cookies

    run = Run(tmp_path, monkeypatch, rotate_session_to="new")

    run.main("--status")

    assert load_cookies(run.session) == {"ci_session": "new"}


def test_report_sends_the_summary_to_the_notifier_and_prints_it(tmp_path, monkeypatch, capsys):
    run = Run(tmp_path, monkeypatch)

    assert run.main("--report") == 0

    printed = capsys.readouterr().out
    assert run.notifier.messages == [printed.rstrip("\n")]
    assert printed.startswith(":car: ronspot-sniper report\n")


def test_status_alone_does_not_notify(tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch)

    run.main("--status")

    assert run.notifier.messages == []


def test_a_stopped_status_exits_one_and_leaves_the_dead_session_alone(
    tmp_path, monkeypatch, capsys
):
    run = Run(tmp_path, monkeypatch, status=401, rotate_session_to="anonymous")
    before = run.session.read_text()

    assert run.main("--status") == 1

    assert capsys.readouterr().out.endswith(":warning: ronspot-sniper stopped: session expired\n")
    assert run.session.read_text() == before


@pytest.mark.parametrize(
    ("local_tz", "note"),
    [("Europe/Madrid", " (given up, past 09:30)"), ("UTC", "")],
)
def test_today_is_given_up_by_the_local_clock_not_dublins(
    tmp_path, monkeypatch, capsys, local_tz, note
):
    extra = f'[sniper]\nweekdays = [0]\nlocal_tz = "{local_tz}"\n'
    run = Run(tmp_path, monkeypatch, config_extra=extra)

    run.main("--status")

    assert f"Still missing: Monday 05/10{note}, Monday 12/10\n" in capsys.readouterr().out


def test_a_status_leaves_out_the_days_already_covered(tmp_path, monkeypatch, capsys):
    run = Run(tmp_path, monkeypatch)
    run.state.write_text(
        json.dumps({"covered": {"2026-10-06": "x"}, "confirmed_at": {"2026-10-06": time.time()}})
    )

    run.main("--status")

    assert (
        "Still missing: Thursday 08/10, Tuesday 13/10, Thursday 15/10\n" in capsys.readouterr().out
    )


def test_a_tick_books_announces_prints_and_saves(tmp_path, monkeypatch, capsys):
    from ronspot_sniper.adapters.state import load_state
    from ronspot_sniper.config import load_cookies

    run = Run(tmp_path, monkeypatch, bookable={"2026-10-06"}, rotate_session_to="new")

    assert run.main() == 0

    assert capsys.readouterr().out == "booked: Tuesday 06/10 — 11 Nivel 3\n"
    assert run.notifier.messages == [":car: Spot booked for Tuesday 06/10 — 11 Nivel 3"]
    assert load_state(run.state).covered == {"2026-10-06": "11 Nivel 3"}
    assert load_cookies(run.session) == {"ci_session": "new"}


def test_a_dry_run_prints_what_it_would_take_and_touches_nothing(tmp_path, monkeypatch, capsys):
    run = Run(tmp_path, monkeypatch, bookable={"2026-10-06"})

    assert run.main("--dry-run") == 0

    assert capsys.readouterr().out == "would book: Tuesday 06/10 — dry run\n"
    assert run.notifier.messages == []
    assert not run.state.exists()
    assert not any(p.endswith("claimSpot") for p in run.transport.paths())


def test_the_session_file_is_read_with_the_configured_ronspot_settings(tmp_path):
    from ronspot_sniper.cli.main import build_gateway
    from ronspot_sniper.config import Settings

    session = tmp_path / "session.json"
    session.write_text(
        '{"cookies": [{"name": "ci_session", "value": "s", "domain": "my.ronspot.ie"}]}'
    )
    config = tmp_path / "config.toml"
    config.write_text(
        '[ronspot]\nguid = "g"\nzone_id = 7\nbase_url = "https://x.test"\n'
        f'vehicle_type_id = 3\nvehicle_fuel_id = 4\n[paths]\nsession = "{session}"\n'
    )

    gateway = build_gateway(Settings.load(config))

    assert gateway.cookies() == {"ci_session": "s"}
    assert (gateway.guid, gateway.zone_id, gateway.base_url) == ("g", 7, "https://x.test")
    assert (gateway.vehicle_type_id, gateway.vehicle_fuel_id) == (3, 4)


def test_the_notifier_is_built_from_the_configured_section(tmp_path):
    from ronspot_sniper.adapters.notify import Discord
    from ronspot_sniper.cli.main import notifier_for
    from ronspot_sniper.config import Settings

    config = tmp_path / "config.toml"
    config.write_text(
        '[ronspot]\nguid = "g"\nzone_id = 7\n[notify]\nkind = "discord"\n'
        '[notify.discord]\nwebhook = "https://x/y"\n'
    )

    assert isinstance(notifier_for(Settings.load(config)), Discord)


def test_the_parser_names_the_program_and_explains_each_flag(capsys):
    help_text = " ".join(build_parser().format_help().split())

    assert help_text.startswith("usage: ronspot-sniper ")
    assert (
        "--dry-run say what it would take, take nothing "
        "--status what I hold and what is missing "
        "--report send that summary to the notifier -v, --verbose"
    ) in help_text
    assert build_parser().parse_args(["-v"]).verbose
    assert build_parser().parse_args([]).config == DEFAULT_CONFIG


@pytest.mark.parametrize(("flags", "level"), [([], logging.WARNING), (["-v"], logging.DEBUG)])
def test_verbose_turns_on_debug_logging_with_a_timestamped_format(
    tmp_path, monkeypatch, flags, level
):
    from ronspot_sniper.cli import main

    seen = {}
    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: seen.update(kwargs))

    main(["--config", str(tmp_path / "missing.toml"), *flags])

    assert seen == {"level": level, "format": "%(asctime)s %(levelname)s %(message)s"}


def test_every_setup_problem_says_exactly_what_to_do(tmp_path, capsys):
    from ronspot_sniper.cli import main

    missing = tmp_path / "missing.toml"
    assert main(["--config", str(missing)]) == 2
    assert capsys.readouterr().err == (
        f"ronspot-sniper: no config at {missing}\n"
        "  generate one with:  node tools/capture.mjs ~/.ronspot\n"
        "  or copy config.example.toml and fill it in\n"
    )

    broken = tmp_path / "broken.toml"
    broken.write_text("[ronspot]\nzone_id = 1\n")
    assert main(["--config", str(broken)]) == 2
    assert capsys.readouterr().err == (
        f"ronspot-sniper: the config at {broken} is broken: 'guid'\n"
        "  compare it with config.example.toml\n"
    )

    nosession = tmp_path / "nosession.toml"
    nosession.write_text(
        f'[ronspot]\nguid = "x"\nzone_id = 1\n[paths]\nsession = "{tmp_path / "none.json"}"\n'
    )
    assert main(["--config", str(nosession)]) == 2
    assert capsys.readouterr().err == (
        f"ronspot-sniper: no session cookie at {tmp_path / 'none.json'}\n"
        "  generate one with:  node tools/capture.mjs\n"
    )

    unusable = tmp_path / "unusable.json"
    unusable.write_text('[{"domain": "ronspot.ie"}]')
    bad = tmp_path / "bad.toml"
    bad.write_text(f'[ronspot]\nguid = "x"\nzone_id = 1\n[paths]\nsession = "{unusable}"\n')
    assert main(["--config", str(bad)]) == 2
    assert capsys.readouterr().err == (
        f"ronspot-sniper: the session cookie at {unusable} is unusable: 'name'\n"
    )


def test_the_window_is_dublins_date_even_when_the_machine_is_elsewhere(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    late = dt.datetime(2026, 10, 5, 23, 30, tzinfo=dt.UTC)
    run = Run(tmp_path, monkeypatch, config_extra="[sniper]\nweekdays = [0]\n", now=late)

    run.main("--status")

    assert "Still missing: Monday 12/10, Monday 19/10\n" in capsys.readouterr().out


def test_status_re_reads_the_whole_window_even_right_after_a_sweep(tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch)
    run.state.write_text(json.dumps({"last_sweep": time.time()}))

    run.main("--status")

    assert run.transport.paths().count("/member/Claim_release") == 3


def test_status_looks_at_today_while_it_is_still_worth_chasing(tmp_path, monkeypatch):
    extra = '[sniper]\nweekdays = [0]\nlocal_tz = "UTC"\n'
    run = Run(tmp_path, monkeypatch, config_extra=extra)

    run.main("--status")

    checked = [f["booking_date"] for p, f in run.transport.calls if p.endswith("DayWise")]
    assert checked == ["2026-10-05"]


def test_the_configured_horizon_sets_how_far_the_status_looks(tmp_path, monkeypatch, capsys):
    extra = '[sniper]\nweekdays = [0]\nhorizon_days = 7\nlocal_tz = "UTC"\n'
    run = Run(tmp_path, monkeypatch, config_extra=extra)

    run.main("--status")

    assert capsys.readouterr().out.endswith("Still missing: Monday 05/10\n")


def test_a_tick_takes_today_while_it_is_still_worth_chasing(tmp_path, monkeypatch, capsys):
    extra = '[sniper]\nweekdays = [0]\nlocal_tz = "UTC"\n'
    run = Run(tmp_path, monkeypatch, config_extra=extra, bookable={"2026-10-05"})

    run.main()

    assert capsys.readouterr().out == "booked: Monday 05/10 — 11 Nivel 3\n"


def test_a_dry_run_alerts_on_the_console_never_through_the_real_notifier(
    tmp_path, monkeypatch, capsys
):
    run = Run(tmp_path, monkeypatch, status=401)

    run.main("--dry-run")

    assert capsys.readouterr().out.startswith(":lock: Ronspot: the session has expired")
    assert run.notifier.messages == []


def test_a_day_given_up_is_neither_checked_nor_booked(tmp_path, monkeypatch, capsys):
    extra = '[sniper]\nweekdays = [0]\nlocal_tz = "Europe/Madrid"\n'
    run = Run(tmp_path, monkeypatch, config_extra=extra, bookable={"2026-10-05"})

    run.main("--status")
    run.main()

    assert not any(p.endswith(("DayWise", "claimSpot")) for p in run.transport.paths())
    assert "booked" not in capsys.readouterr().out
