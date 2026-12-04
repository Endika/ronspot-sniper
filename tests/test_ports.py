from ronspot_sniper.ports import RateLimited


def test_a_rate_limit_keeps_its_status_and_says_it():
    error = RateLimited(429)

    assert error.status == 429
    assert str(error) == "service answered 429"
