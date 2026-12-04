"""The HTTP adapter against the real captured portal responses."""

import datetime as dt
import json
import logging

import pytest
import requests

from ronspot_sniper.adapters.ronspot import RonspotGateway
from ronspot_sniper.adapters.ronspot.parsing import parse_confirmation, parse_day, to_int
from ronspot_sniper.domain import Booking
from ronspot_sniper.ports import BookingGateway, RateLimited, SessionExpired, Unreachable
from tests.fakes import FakeTransport, fixture

GUID = "00000000-0000-0000-0000-000000000000"
ZONE = 1234
CLAIM_TOKEN = json.loads(fixture("claim_ok.json"))["ronspot_token"]
WEEK_OPEN_TOKEN = json.loads(fixture("week_open.json"))["ronspot_token"]


def build(transport: FakeTransport, sleeps: list[float] | None = None) -> RonspotGateway:
    return RonspotGateway(
        {"ci_session": "x"},
        GUID,
        ZONE,
        transport=transport,
        sleep=(lambda _: None) if sleeps is None else sleeps.append,
    )


def test_the_adapter_satisfies_the_port():
    assert isinstance(build(FakeTransport()), BookingGateway)


def test_week_parses_the_real_calendar():
    week = build(FakeTransport(weeks={"2026-09-28": "week_full.json"})).week(dt.date(2026, 9, 28))

    assert [d.date.isoformat() for d in week.days][:2] == ["2026-09-28", "2026-09-29"]
    tuesday = week.days[1]
    assert tuesday.mine and tuesday.spot_id == 25219 and tuesday.bay == "22 Nivel 4"
    assert not week.days[0].mine and week.days[0].bay == ""


def test_the_calendar_availability_is_recorded_but_never_decides():
    """week_open claims six free days; that is the field that proved untrue."""
    days = (
        build(FakeTransport(weeks={"2026-10-05": "week_open.json"})).week(dt.date(2026, 10, 5)).days
    )

    assert sum(d.calendar_says_free for d in days) == 6
    assert all(d.worth_trying for d in days)


def test_bookable_is_true_only_when_ronspot_offers_a_vehicle():
    gateway = build(FakeTransport(bookable={"2026-09-30"}))

    assert gateway.bookable(dt.date(2026, 9, 30))
    assert not gateway.bookable(dt.date(2026, 10, 8))


def test_claim_sends_exactly_what_the_browser_sent():
    transport = FakeTransport(weeks={"2026-10-05": "week_open.json"})
    gateway = build(transport)
    gateway.week(dt.date(2026, 10, 5))

    result = gateway.claim(dt.date(2026, 10, 8))

    assert result.accepted and result.message == "Success"
    assert transport.body("claimSpot") == {
        "booking_date": "2026-10-08",
        "CollegesGuID": GUID,
        "day_no": "8",
        "car_park_id": str(ZONE),
        "VehicleTypeId": "2",
        "VehicleFuelId": "2",
        "VehicleAccessibleId": "",
        "VehicleShareableId": "",
        "ronspot_token": WEEK_OPEN_TOKEN,
    }


def test_claim_fetches_a_token_when_it_has_none():
    transport = FakeTransport(weeks={"2026-10-05": "week_open.json"})

    build(transport).claim(dt.date(2026, 10, 8))

    assert transport.paths()[0].endswith("Claim_release")


def test_claim_rotates_the_token_for_the_next_call():
    transport = FakeTransport(weeks={"2026-10-05": "week_open.json"})
    gateway = build(transport)
    gateway.week(dt.date(2026, 10, 5))
    gateway.claim(dt.date(2026, 10, 8))

    gateway.claim(dt.date(2026, 10, 15))

    second = [f for p, f in transport.calls if p.endswith("claimSpot")][1]
    assert second["ronspot_token"] == CLAIM_TOKEN


def test_confirm_waits_for_the_queue_then_returns_the_bay():
    transport = FakeTransport(pending=["pending_wait.json", "pending_wait.json", "pending_ok.json"])

    booking = build(transport).confirm(dt.date(2026, 10, 5))

    assert booking == Booking(dt.date(2026, 10, 5), 25228, "11 Nivel 3")


def test_confirm_gives_up_when_ronspot_never_confirms():
    transport = FakeTransport(pending=["pending_wait.json"])

    assert build(transport).confirm(dt.date(2026, 10, 5), tries=3) is None


def test_release_hands_the_booking_back():
    transport = FakeTransport()

    assert build(transport).release(Booking(dt.date(2026, 10, 5), 25228, "11 Nivel 3"))
    assert transport.body("releaseAssignSpot")["SpotID"] == "25228"


def test_the_session_ronspot_rotates_is_handed_back():
    gateway = build(FakeTransport(rotate_session_to="rotated"))

    gateway.week(dt.date(2026, 9, 28))

    assert gateway.cookies() == {"ci_session": "rotated"}


def test_an_expired_cookie_is_told_apart_from_a_real_answer():
    with pytest.raises(SessionExpired):
        build(FakeTransport(weeks={"2026-09-28": "login.html"})).week(dt.date(2026, 9, 28))


def test_a_401_is_an_expired_session_so_the_alert_goes_out():
    with pytest.raises(SessionExpired):
        build(FakeTransport(status=401)).week(dt.date(2026, 9, 28))


@pytest.mark.parametrize("status", [403, 429])
def test_rate_limits_surface_as_their_own_error(status):
    with pytest.raises(RateLimited) as caught:
        build(FakeTransport(status=status)).week(dt.date(2026, 9, 28))
    assert caught.value.status == status


def test_a_server_error_is_not_a_crash():
    """A 500 used to break the tick with a traceback and leave the state unsaved."""
    with pytest.raises(Unreachable):
        build(FakeTransport(status=500)).week(dt.date(2026, 9, 28))


def test_a_network_outage_has_its_own_error():
    """The router reboots at 04:00; that is neither Ronspot's fault nor the cookie's."""
    with pytest.raises(Unreachable):
        build(FakeTransport(offline=True)).week(dt.date(2026, 9, 28))


def test_the_vehicle_check_also_survives_the_outage():
    with pytest.raises(Unreachable):
        build(FakeTransport(offline=True)).bookable(dt.date(2026, 9, 28))


def test_a_login_page_on_the_vehicle_check_is_not_read_as_availability():
    """Without the sentinel, an HTML page carrying any <select> counted as a free spot."""
    html = '<!DOCTYPE html><select id="lang"><option>es</option></select><form id="login-form">'

    with pytest.raises(SessionExpired):
        build(FakeTransport(vehicles_body=html)).bookable(dt.date(2026, 9, 30))


def test_a_rate_limit_on_the_vehicle_check_is_told_apart():
    with pytest.raises(RateLimited):
        build(FakeTransport(vehicles_status=429)).bookable(dt.date(2026, 9, 30))


WEEK_REQUEST = {
    "car_park_id": str(ZONE),
    "CollegesGuID": GUID,
    "StartDate": "2026-09-28",
    "refreshicon": "1",
    "filterByJson": "",
}


def test_a_week_is_requested_the_way_the_browser_does_with_a_timeout():
    transport = FakeTransport()

    week = build(transport).week(dt.date(2026, 9, 28))

    assert transport.body("Claim_release") == WEEK_REQUEST
    assert transport.urls == ["https://my.ronspot.ie/member/Claim_release"]
    assert transport.timeouts == [20]
    assert week.start == dt.date(2026, 9, 28)


def test_a_calendar_without_days_is_an_empty_week():
    week = build(FakeTransport(body="{}")).week(dt.date(2026, 9, 28))

    assert week.days == ()


def test_only_trailing_slashes_are_trimmed_from_the_base_url():
    transport = FakeTransport()
    gateway = RonspotGateway({}, GUID, ZONE, base_url="https://x.test/appX//", transport=transport)

    gateway.week(dt.date(2026, 9, 28))

    assert transport.urls == ["https://x.test/appX/member/Claim_release"]


def test_the_vehicle_check_is_requested_the_way_the_browser_does():
    transport = FakeTransport()

    build(transport).bookable(dt.date(2026, 9, 30))

    assert transport.body("GetAvalablevehicleTypeDayWise") == {
        "booking_date": "2026-09-30",
        "GuId": GUID,
        "car_park_id": str(ZONE),
        "filterByJson": "",
        "liftSpotAvailable": "1",
        "call_from": "calendar",
    }


def test_a_claim_without_a_token_reads_the_monday_of_its_week_first():
    transport = FakeTransport()

    build(transport).claim(dt.date(2026, 10, 8))

    assert transport.calls[0][1]["StartDate"] == "2026-10-05"


@pytest.mark.parametrize(
    ("answer", "accepted", "message"),
    [
        (
            '{"ResponseCode": 400, "ErrorMessage": "No spots", "Message": "Failed"}',
            False,
            "No spots",
        ),
        ('{"ResponseCode": "200", "ErrorMessage": "", "Message": "Success"}', True, "Success"),
        ('{"ResponseCode": 500}', False, ""),
    ],
)
def test_a_claim_answer_is_read_as_accepted_plus_the_most_specific_message(
    answer, accepted, message
):
    gateway = build(FakeTransport(body=answer))
    gateway._token = "t"

    result = gateway.claim(dt.date(2026, 10, 8))

    assert (result.accepted, result.message) == (accepted, message)


def test_confirm_asks_the_way_the_browser_does_and_by_default_tries_eight_times():
    transport = FakeTransport(pending=["pending_wait.json"])
    sleeps: list[float] = []

    assert build(transport, sleeps).confirm(dt.date(2026, 10, 5)) is None

    assert transport.body("getPendingClaimStatus") == {
        "date": "2026-10-05",
        "GuId": GUID,
        "ZoneID": str(ZONE),
        "isGuest": "0",
        "Type": "1",
    }
    assert transport.paths().count("/index.php/member/claim_release/getPendingClaimStatus") == 8
    assert sleeps == [1.5] * 7


def test_confirm_waits_the_given_gap_between_tries_and_not_after_the_last():
    transport = FakeTransport(pending=["pending_wait.json"])
    sleeps: list[float] = []

    build(transport, sleeps).confirm(dt.date(2026, 10, 5), tries=3, gap=0.25)

    assert len(transport.calls) == 3
    assert sleeps == [0.25, 0.25]


def test_confirm_does_not_wait_once_the_booking_is_firm():
    sleeps: list[float] = []

    build(FakeTransport(pending=["pending_ok.json"]), sleeps).confirm(dt.date(2026, 10, 5))

    assert sleeps == []


def test_release_sends_the_booking_and_the_current_token():
    transport = FakeTransport()

    build(transport).release(Booking(dt.date(2026, 10, 5), 25228, "11 Nivel 3"))

    assert transport.body("releaseAssignSpot") == {
        "release_date": "2026-10-05",
        "CollegesGuID": GUID,
        "day_no": "5",
        "spot": "11 Nivel 3",
        "SpotID": "25228",
        "car_park_id": str(ZONE),
        "ronspot_token": "",
    }


def test_the_real_session_carries_the_seed_cookies_and_the_browser_headers():
    gateway = RonspotGateway({"ci_session": "x"}, GUID, ZONE)

    assert gateway.cookies() == {"ci_session": "x"}
    headers = gateway._http.headers  # type: ignore[attr-defined]
    assert headers["X-Requested-With"] == "XMLHttpRequest"
    assert headers["User-Agent"] == "Mozilla/5.0 (X11; Linux armv7l) ronspot-sniper"
    assert headers["Referer"] == "https://my.ronspot.ie/member/Claim_release"
    jar = gateway._http.cookies  # type: ignore[attr-defined]
    request = requests.Request("POST", "https://my.ronspot.ie/member/Claim_release").prepare()
    assert requests.cookies.get_cookie_header(jar, request) == "ci_session=x"  # type: ignore[no-untyped-call]


def test_only_ronspots_non_empty_cookies_are_handed_back():
    gateway = build(FakeTransport())
    jar = gateway._http.cookies  # type: ignore[attr-defined]
    jar.set("ci_session", "s", domain="my.ronspot.ie")
    jar.set("blank", "", domain="my.ronspot.ie")
    jar.set("other", "o", domain="www.google.com")

    assert gateway.cookies() == {"ci_session": "s"}


def test_a_transport_without_a_cookie_jar_has_no_session_to_hand_back():
    class Bare:
        def post(self, *args, **kwargs):
            raise AssertionError("not used")

    gateway = RonspotGateway({}, GUID, ZONE, transport=Bare())

    assert gateway.cookies() == {}


@pytest.mark.parametrize(
    ("transport", "error", "message"),
    [
        (
            FakeTransport(offline=True),
            Unreachable,
            "/member/Claim_release: the router is rebooting",
        ),
        (FakeTransport(status=401), SessionExpired, "/member/Claim_release: HTTP 401"),
        (FakeTransport(status=400), Unreachable, "/member/Claim_release: HTTP 400"),
        (FakeTransport(body="<!DOCTYPE html>"), SessionExpired, "/member/Claim_release"),
        (
            FakeTransport(body="  \n<!DOCTYPE html><p>maintenance</p>"),
            SessionExpired,
            "/member/Claim_release",
        ),
        (FakeTransport(body='{"form": "login-form"}'), SessionExpired, "/member/Claim_release"),
        (
            FakeTransport(body="not json"),
            SessionExpired,
            "/member/Claim_release: answer is not JSON",
        ),
    ],
)
def test_every_way_the_portal_can_fail_names_the_call_that_failed(transport, error, message):
    with pytest.raises(error) as caught:
        build(transport).week(dt.date(2026, 9, 28))

    assert str(caught.value) == message


def test_a_client_error_is_logged_with_its_status_and_path(caplog):
    with caplog.at_level(logging.WARNING), pytest.raises(Unreachable):
        build(FakeTransport(status=400)).week(dt.date(2026, 9, 28))

    assert caplog.messages == ["Ronspot answered 400 on /member/Claim_release"]


def test_a_redirect_with_a_normal_body_is_not_an_error():
    assert build(FakeTransport(status=200, body='{"future_dates": []}')).week(dt.date(2026, 9, 28))


@pytest.mark.parametrize("value", ["", "  ", None, "abc", 0, "0"])
def test_to_int_reads_everything_ronspot_uses_for_nothing_as_zero(value):
    assert to_int(value) == 0


def test_to_int_reads_numbers_and_numeric_strings():
    assert (to_int(7), to_int(" 12 "), to_int("3")) == (7, 12, 3)


@pytest.mark.parametrize(
    ("raw", "logged"),
    [({"Full_Date": "not-a-date"}, "'not-a-date'"), ({"Spotavailable": 1}, "None")],
)
def test_an_unreadable_day_is_skipped_and_logged_instead_of_killing_the_week(raw, logged, caplog):
    assert parse_day(raw) is None
    assert caplog.messages == [f"unreadable calendar day, skipping it: {logged}"]


def test_a_day_with_only_a_date_reads_as_empty_and_free_of_everything():
    parsed = parse_day({"Full_Date": "2026-09-30"})

    assert parsed is not None
    assert (parsed.free_bays, parsed.spot_id, parsed.bay) == (0, 0, "")
    assert not parsed.blocked and not parsed.calendar_says_free


def test_a_day_reads_its_free_bays_and_the_placeholder_bay_zero():
    parsed = parse_day(
        {"Full_Date": "2026-09-30", "AvailableParkingBay": "3", "ParkingBayNumber": "0"}
    )

    assert parsed is not None
    assert (parsed.free_bays, parsed.bay) == (3, "")


@pytest.mark.parametrize(
    ("flags", "blocked"),
    [
        ({"varIsBlocked": 1}, True),
        ({"varIsSemiBlocked": "1"}, True),
        ({"varIsBlocked": 0, "varIsSemiBlocked": 0}, False),
        ({"varIsBlocked": 2, "varIsSemiBlocked": 2}, False),
    ],
)
def test_a_day_is_blocked_when_either_block_flag_is_exactly_one(flags, blocked):
    parsed = parse_day({"Full_Date": "2026-09-30", **flags})

    assert parsed is not None and parsed.blocked is blocked


def row(date: str, successful: str, bay: str | None = None, spot: int = 25228) -> dict[str, object]:
    out: dict[str, object] = {"Full_Date": date, "isClaimSuccessful": successful, "SpotID": spot}
    if bay is not None:
        out["ParkingBayNumber"] = bay
    return out


TARGET = dt.date(2026, 10, 5)


@pytest.mark.parametrize("payload", [{}, {"Records": {}}, {"Records": {"Schedule": []}}])
def test_a_pending_answer_without_a_schedule_is_not_a_booking_yet(payload):
    assert parse_confirmation(payload, TARGET) is None


def test_a_confirmation_skips_other_dates_and_unconfirmed_rows_to_find_its_own():
    schedule = [
        row("2026-10-04", "1"),
        row("2026-10-05", "0", "9"),
        row("2026-10-05", "1", "11 N3"),
    ]

    booking = parse_confirmation({"Records": {"Schedule": schedule}}, TARGET)

    assert booking == Booking(TARGET, 25228, "11 N3")


def test_a_confirmed_row_without_a_bay_has_an_empty_bay():
    booking = parse_confirmation({"Records": {"Schedule": [row("2026-10-05", "1")]}}, TARGET)

    assert booking == Booking(TARGET, 25228, "")
