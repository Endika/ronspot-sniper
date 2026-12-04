import datetime as dt
from dataclasses import replace

from ronspot_sniper.application import daily_summary, pretty_date, spots_taken
from ronspot_sniper.domain import Booking
from ronspot_sniper.domain.state import State
from tests.fakes import day

TUE = dt.date(2026, 10, 6)


def test_one_spot_reads_as_a_sentence():
    assert spots_taken([Booking(TUE, 1, "11 Level 3")]) == (
        ":car: Spot booked for Tuesday 06/10 — 11 Level 3"
    )


def test_several_spots_go_in_one_message_not_one_each():
    text = spots_taken([Booking(TUE, 1, "11 Level 3"), Booking(dt.date(2026, 10, 8), 2, "")])

    assert text == (
        ":car: 2 spots booked:\n• Tuesday 06/10 — 11 Level 3\n• Thursday 08/10 — no number"
    )


def test_pretty_date_names_the_weekday():
    assert pretty_date(dt.date(2026, 10, 8)) == "Thursday 08/10"


def test_the_report_covers_the_case_that_sends_no_message():
    """Winning a spot already alerts you; what alerts nobody is NOT winning one."""
    text = daily_summary(
        [
            day("2026-10-08", mine=True, bay="21 Level 4"),
            replace(day("2026-10-13", mine=True), bay=""),
        ],
        [TUE, dt.date(2026, 10, 8), dt.date(2026, 10, 13)],
        State(rejected={"2026-10-06": 3, "2026-10-13": 0}),
        today=TUE,
        give_up_at=dt.time(9, 30),
        include_today=False,
    )

    assert text == (
        ":car: ronspot-sniper report\n"
        "Already yours: Thursday 08/10 — 21 Level 4, Tuesday 13/10 — no number\n"
        "Still missing: Tuesday 06/10 (given up, past 09:30) (3 rejections), "
        "Thursday 08/10, Tuesday 13/10"
    )


def test_a_day_still_chased_carries_no_given_up_note():
    for give_up_at, include_today in ((None, False), (dt.time(9, 30), True)):
        text = daily_summary(
            [], [TUE], State(), today=TUE, give_up_at=give_up_at, include_today=include_today
        )

        assert text.endswith("Still missing: Tuesday 06/10")


def test_a_later_day_is_never_marked_given_up():
    text = daily_summary(
        [],
        [dt.date(2026, 10, 8)],
        State(),
        today=TUE,
        give_up_at=dt.time(9, 30),
        include_today=False,
    )

    assert text.endswith("Still missing: Thursday 08/10")


def test_the_report_says_so_when_nothing_is_missing():
    text = daily_summary([], [], State(), today=TUE, give_up_at=None, include_today=True)

    assert text == (
        ":car: ronspot-sniper report\n"
        "Already yours: none\n"
        "Still missing: nothing, the whole window is covered"
    )


def test_the_report_shouts_when_the_sniper_is_stuck():
    text = daily_summary(
        [], [], State(), today=TUE, give_up_at=None, include_today=True, stopped="session expired"
    )

    assert text == ":warning: ronspot-sniper stopped: session expired"
