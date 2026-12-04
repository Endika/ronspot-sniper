"""The use case against an in-memory parking service. No HTTP anywhere in here."""

import datetime as dt
import logging
from typing import Any

import pytest

from ronspot_sniper.application import TickReport, run_tick
from ronspot_sniper.application.report import SESSION_EXPIRED
from ronspot_sniper.domain import Booking, Day, SniperConfig
from ronspot_sniper.domain.state import State
from ronspot_sniper.ports import RateLimited, SessionExpired, Unreachable
from tests.fakes import FakeGateway, FakeNotifier, day

TODAY = dt.date(2026, 10, 5)  # a Monday
TUE, THU = dt.date(2026, 10, 6), dt.date(2026, 10, 8)


def config(**kwargs: Any) -> SniperConfig:
    base = {
        "weekdays": frozenset({1, 3}),
        "horizon_days": 14,
        "resync_seconds": 1800,
        "confirm_tries": 3,
        "confirm_gap": 0.0,
    }
    return SniperConfig(**{**base, **kwargs})


def tick(
    gateway: FakeGateway,
    state: State | None = None,
    notifier: FakeNotifier | None = None,
    *,
    now: float = 0.0,
    cfg: SniperConfig | None = None,
    **kwargs: bool,
) -> tuple[TickReport, State, FakeNotifier]:
    state = state if state is not None else State()
    notifier = notifier or FakeNotifier()
    report = run_tick(gateway, state, notifier, cfg or config(), today=TODAY, now=now, **kwargs)
    return report, state, notifier


def open_week() -> list[Day]:
    return [day("2026-10-06"), day("2026-10-07"), day("2026-10-08")]


def test_a_free_tuesday_is_claimed_confirmed_and_announced():
    gateway = FakeGateway(open_week(), bookable={"2026-10-06"})

    report, state, notifier = tick(gateway)

    assert [b.date for b in report.booked] == [TUE]
    assert report.booked[0].bay == "11 Level 3"
    assert state.covered == {"2026-10-06": "11 Level 3"}
    assert notifier.messages == [":car: Spot booked for Tuesday 06/10 — 11 Level 3"]


def test_two_days_at_once_are_announced_in_a_single_message():
    gateway = FakeGateway(open_week(), bookable={"2026-10-06", "2026-10-08"})

    report, _, notifier = tick(gateway)

    assert len(report.booked) == 2
    assert len(notifier.messages) == 1
    assert notifier.messages[0].startswith(":car: 2 spots booked")


def test_the_lying_calendar_never_triggers_a_claim():
    """Every day claims to be free and none is bookable. This is the case that sent two
    notifications to a phone at one in the morning; it must not happen again."""
    gateway = FakeGateway([day(d, free=True) for d in ("2026-10-06", "2026-10-08")], bookable=set())

    report, _, notifier = tick(gateway)

    assert report.booked == [] and report.failed == []
    assert report.phantom == [TUE, THU]
    assert not gateway.did("claim")
    assert notifier.messages == []


def test_days_already_booked_are_left_alone():
    gateway = FakeGateway(
        [day("2026-10-06", mine=True), day("2026-10-08", mine=True)],
        bookable={"2026-10-06", "2026-10-08"},
    )

    report, state, notifier = tick(gateway)

    assert report.booked == [] and not gateway.did("claim")
    assert set(state.covered) == {"2026-10-06", "2026-10-08"}
    assert notifier.messages == []


def test_a_rejected_claim_is_counted_and_not_announced():
    gateway = FakeGateway(open_week(), bookable={"2026-10-06"}, claim_accepted=False)

    report, state, notifier = tick(gateway)

    assert report.booked == [] and report.failed[0][0] == TUE
    assert state.rejected["2026-10-06"] == 1
    assert notifier.messages == []


def test_a_queued_claim_that_never_confirms_counts_as_rejected():
    gateway = FakeGateway(open_week(), bookable={"2026-10-06"}, confirms=False)

    report, state, _ = tick(gateway)

    assert report.booked == []
    assert state.rejected["2026-10-06"] == 1


def test_a_rejected_day_is_tried_again_on_the_next_tick():
    """A rejection usually means somebody beat you to it, not that the day is impossible."""
    gateway = FakeGateway(open_week(), bookable={"2026-10-06"})

    report, state, _ = tick(gateway, State(rejected={"2026-10-06": 7}))

    assert [b.date for b in report.booked] == [TUE]
    assert "2026-10-06" not in state.rejected


def test_a_sweep_does_not_forget_a_booking_the_calendar_has_not_caught_up_with():
    """Ronspot's queue is asynchronous: trusting only the calendar during a sweep drops
    the fresh booking and asks for it again, ending in a rejection and a notification."""
    state = State()
    first = FakeGateway(open_week(), bookable={"2026-10-06"})
    tick(first, state, now=0.0)
    assert "2026-10-06" in state.covered

    second = FakeGateway(open_week(), bookable={"2026-10-06"})
    report, state, _ = tick(second, state, now=60.0, full_sweep=True)

    assert report.booked == [] and not second.did("claim")
    assert "2026-10-06" in state.covered


def test_with_every_target_booked_a_tick_costs_nothing():
    covered = dict.fromkeys(("2026-10-06", "2026-10-08", "2026-10-13", "2026-10-15"), "21 Level 4")
    gateway = FakeGateway(open_week(), bookable={"2026-10-06"})

    report, _, notifier = tick(gateway, State(covered=covered), now=60.0)

    assert gateway.calls == []
    assert report.polled_weeks == 0 and notifier.messages == []


def test_the_half_hourly_sweep_still_runs_and_keeps_the_session_warm():
    covered = dict.fromkeys(("2026-10-06", "2026-10-08", "2026-10-13", "2026-10-15"), "21 Level 4")
    gateway = FakeGateway(open_week())

    report, _, _ = tick(gateway, State(covered=covered), now=1801.0)

    assert report.polled_weeks == 3 and not gateway.did("claim")


def test_the_nightly_router_reboot_is_a_quiet_non_event():
    """Two minutes without network every morning: no alert, no backoff, no state change."""
    gateway = FakeGateway(raises=Unreachable("router"))

    report, state, notifier = tick(gateway)

    assert report.stopped == "no network"
    assert notifier.messages == [] and state.backoff_level == 0


def test_after_the_router_is_back_the_next_tick_works_normally():
    state = State()
    tick(FakeGateway(raises=Unreachable("router")), state)

    report, state, notifier = tick(FakeGateway(open_week(), bookable={"2026-10-06"}), state)

    assert [b.date for b in report.booked] == [TUE]
    assert len(notifier.messages) == 1


def test_a_rate_limit_parks_the_next_tick_without_a_single_request():
    state = State()
    report, state, _ = tick(FakeGateway(raises=RateLimited(429)), state)
    assert "rate limit 429" in report.stopped

    quiet = FakeGateway(open_week(), bookable={"2026-10-06"})
    report2, _, _ = tick(quiet, state, now=1.0)

    assert report2.stopped == "backoff" and quiet.calls == []


def test_backoff_escalates_when_the_limit_comes_from_the_vehicle_check():
    """`relax()` used to run before the booking loop, so the level reset every tick and
    Ronspot got hammered every five minutes forever."""
    state = State()
    waits = []
    for n in range(3):
        gateway = FakeGateway(open_week(), raises=RateLimited(429), raises_on="bookable")
        before = state.blocked_until
        tick(gateway, state, now=float(n * 10_000))
        waits.append(state.blocked_until - max(before, float(n * 10_000)))

    assert waits == [300.0, 600.0, 1200.0]


def test_the_expiry_alert_is_sent_once_and_retried_when_the_notifier_is_down():
    notifier = FakeNotifier(working=False)
    state = State()
    _, state, _ = tick(FakeGateway(raises=SessionExpired("login")), state, notifier)
    assert not state.session_alert_sent

    notifier.working = True
    _, state, _ = tick(FakeGateway(raises=SessionExpired("login")), state, notifier)
    assert state.session_alert_sent

    _, state, _ = tick(FakeGateway(raises=SessionExpired("login")), state, notifier)
    assert len(notifier.messages) == 2


def test_dry_run_looks_but_does_not_touch():
    gateway = FakeGateway(open_week(), bookable={"2026-10-06", "2026-10-08"})

    report, state, notifier = tick(gateway, dry_run=True)

    assert len(report.booked) == 2
    assert not gateway.did("claim")
    assert notifier.messages == [] and state.covered == {}


def test_the_cutoff_keeps_the_tick_off_the_current_day():
    gateway = FakeGateway([day("2026-10-05"), day("2026-10-06")], bookable={"2026-10-06"})

    report, _, _ = tick(gateway, include_today=False)

    assert [b.date for b in report.booked] == [TUE]


def test_today_is_chased_unless_the_caller_gives_it_up():
    gateway = FakeGateway([day("2026-10-05")], bookable={"2026-10-05"})
    state = State(covered={"2026-10-12": "x"})

    report, _, _ = tick(gateway, state, cfg=config(weekdays=frozenset({0})))

    assert [b.date for b in report.booked] == [TODAY]


def test_the_window_comes_from_the_config():
    gateway = FakeGateway(
        [day("2026-10-06", mine=True), day("2026-10-13", mine=True), day("2026-10-20")],
        bookable={"2026-10-13"},
    )

    report, _, _ = tick(gateway, cfg=config(horizon_days=7), full_sweep=True)

    assert report.polled_weeks == 2
    assert [d.date for d in report.mine] == [TUE]
    assert gateway.claimed == []


@pytest.mark.parametrize(
    ("last_sweep", "now", "sweeps"),
    [(0.0, 1800.0, True), (0.0, 1799.0, False), (1000.0, 1800.0, False)],
)
def test_the_full_sweep_runs_once_the_resync_interval_has_passed(last_sweep, now, sweeps):
    covered = dict.fromkeys(("2026-10-06", "2026-10-08", "2026-10-13", "2026-10-15"), "x")
    gateway = FakeGateway(open_week())

    report, _, _ = tick(gateway, State(covered=covered, last_sweep=last_sweep), now=now)

    assert (report.polled_weeks == 3) is sweeps


def test_a_rate_limit_says_how_long_it_pauses_and_logs_it(caplog):
    state = State()

    with caplog.at_level(logging.WARNING):
        report, _, _ = tick(FakeGateway(raises=RateLimited(429)), state, now=1000.0)

    assert report.stopped == "rate limit 429: paused 5 min"
    assert state.blocked_until == 1300.0
    assert caplog.messages == ["rate limit 429: paused 5 min"]


def test_the_pause_is_reported_in_minutes_at_the_ceiling():
    report, _, _ = tick(FakeGateway(raises=RateLimited(429)), State(backoff_level=5))

    assert report.stopped == "rate limit 429: paused 120 min"


def test_the_pause_while_booking_is_reported_in_minutes_at_the_ceiling():
    gateway = FakeGateway(open_week(), raises=RateLimited(429), raises_on="bookable")

    report, _, _ = tick(gateway, State(backoff_level=5))

    assert report.stopped == "rate limit 429 while booking: paused 120 min"


def test_a_day_given_up_neither_costs_a_request_nor_gets_claimed():
    cfg = config(weekdays=frozenset({0, 1}))
    gateway = FakeGateway(
        [day("2026-10-05"), day("2026-10-06")], bookable={"2026-10-05", "2026-10-06"}
    )

    report, _, _ = tick(gateway, cfg=cfg, include_today=False, full_sweep=True)
    assert gateway.claimed == [TUE]

    idle = FakeGateway([day("2026-10-05")], bookable={"2026-10-05"})
    report, _, _ = tick(
        idle,
        State(covered={"2026-10-12": "x"}),
        cfg=config(weekdays=frozenset({0})),
        include_today=False,
    )
    assert report.polled_weeks == 0


def test_no_network_is_logged_at_debug_level_only(caplog):
    with caplog.at_level(logging.DEBUG):
        tick(FakeGateway(raises=Unreachable("router")))

    assert caplog.messages == ["no network while reading the calendar: router"]


def test_an_expired_session_is_reported_and_alerted_once():
    report, state, notifier = tick(FakeGateway(raises=SessionExpired("login")))

    assert report.stopped == "session expired"
    assert notifier.messages == [SESSION_EXPIRED]
    assert state.session_alert_sent is True


def test_a_good_read_re_arms_the_expiry_alert():
    _, state, _ = tick(FakeGateway(open_week()), State(session_alert_sent=True))

    assert state.session_alert_sent is False


def test_the_report_lists_what_i_already_hold():
    held = [day("2026-10-06", mine=True), day("2026-10-08", mine=True)]

    report, _, _ = tick(FakeGateway(held))

    assert report.mine == held


def test_a_sweep_keeps_recent_confirmations_the_calendar_lacks_and_drops_stale_ones():
    now = 2000.0
    state = State(
        covered={"2026-10-06": "11 Level 3"},
        confirmed_at={
            "2026-10-06": now - 899,
            "2026-10-08": now - 1,
            "2026-10-13": now - 900,
        },
    )

    tick(FakeGateway(open_week()), state, now=now, full_sweep=True, dry_run=True)

    assert state.covered == {"2026-10-06": "11 Level 3", "2026-10-08": ""}


def test_a_dry_run_reports_a_placeholder_booking_for_each_bookable_day():
    gateway = FakeGateway(open_week(), bookable={"2026-10-06"})

    report, _, _ = tick(gateway, dry_run=True)

    assert report.booked == [Booking(TUE, 0, "dry run")]


def test_a_covered_day_does_not_stop_the_ones_after_it():
    state = State(covered={"2026-10-06": "x"})
    gateway = FakeGateway(open_week(), bookable={"2026-10-08"})

    report, _, _ = tick(gateway, state, now=1.0)

    assert [b.date for b in report.booked] == [THU]


def test_the_claim_and_confirmation_are_asked_for_the_right_day_with_the_configured_patience():
    gateway = FakeGateway(open_week(), bookable={"2026-10-06"})

    tick(gateway, cfg=config(confirm_tries=5, confirm_gap=0.5))

    assert gateway.claimed == [TUE]
    assert gateway.confirmations == [(TUE, 5, 0.5)]


def test_a_rejected_claim_keeps_its_reason_and_does_not_stop_the_next_day():
    gateway = FakeGateway(
        open_week(), bookable={"2026-10-06", "2026-10-08"}, rejected_days={"2026-10-06"}
    )

    report, state, _ = tick(gateway, State(rejected={"2026-10-06": 2}))

    assert report.failed == [(TUE, "no room")]
    assert state.rejected["2026-10-06"] == 3
    assert [b.date for b in report.booked] == [THU]


def test_a_rejection_without_a_message_still_says_something():
    gateway = FakeGateway(
        open_week(), bookable={"2026-10-06"}, claim_accepted=False, claim_message=""
    )

    report, _, _ = tick(gateway)

    assert report.failed == [(TUE, "rejected without a reason")]


def test_an_unconfirmed_claim_is_counted_and_does_not_stop_the_next_day():
    gateway = FakeGateway(
        open_week(), bookable={"2026-10-06", "2026-10-08"}, unconfirmed_days={"2026-10-06"}
    )

    report, state, _ = tick(gateway, State(rejected={"2026-10-06": 2}))

    assert report.failed == [(TUE, "queued, Ronspot never confirmed it")]
    assert state.rejected["2026-10-06"] == 3
    assert [b.date for b in report.booked] == [THU]


@pytest.mark.parametrize(
    ("error", "stopped"),
    [
        (RateLimited(429), "rate limit 429 while booking: paused 5 min"),
        (Unreachable("router"), "no network"),
        (SessionExpired("login"), "session expired"),
    ],
)
def test_a_failure_while_booking_stops_the_loop_but_still_announces_what_was_won(error, stopped):
    gateway = FakeGateway(
        open_week(), bookable={"2026-10-06"}, raises_for_days={"2026-10-08": error}
    )

    report, state, notifier = tick(gateway)

    assert report.stopped == stopped
    assert [b.date for b in report.booked] == [TUE]
    assert notifier.messages == [":car: Spot booked for Tuesday 06/10 — 11 Level 3"]
    assert (state.backoff_level, state.blocked_until) == (
        (1, 300.0) if "rate" in stopped else (0, 0.0)
    )
