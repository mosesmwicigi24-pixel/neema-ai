from datetime import datetime, timezone

import pytest

from app.services import new_year_greeting as seasonal


@pytest.mark.parametrize(("instant", "expected"), [
    ("2026-12-31T20:59:59+00:00", False),
    ("2026-12-31T21:00:00+00:00", True),
    ("2027-01-15T20:59:59+00:00", True),
    ("2027-01-15T21:00:00+00:00", False),
    ("2028-01-01T09:00:00+00:00", False),
])
def test_nairobi_season(instant, expected):
    assert seasonal.active(datetime.fromisoformat(instant)) == expected


@pytest.mark.parametrize(("profile", "address"), [
    ("Moses Mwicigi", "Moses"), ("Pastor Moses N.", "Pastor Moses"),
    ("John 14:14", ""), ("Grace Ministries", ""), ("Unknown", ""), (None, ""),
])
def test_salutation_uses_only_actual_personal_names(profile, address):
    assert seasonal.salutation(profile) == address


def test_approved_english_and_swahili_greetings():
    assert seasonal.greeting("en", "Moses") == (
        "Happy and blessed New Year 2027, Moses! May this year be filled with God's grace, "
        "favour and abundant blessings."
    ).replace("God's", "God’s")
    assert seasonal.greeting("sw", "Pastor Moses").startswith(
        "Heri ya mwaka mpya wa 2027 wenye baraka, Pastor Moses!")
    assert seasonal.greeting("en", "").startswith("Happy and blessed New Year 2027!")


@pytest.mark.parametrize(("reply", "expected"), [
    ("Good morning, Moses! We have silver trays.", "We have silver trays."),
    ("Good evening, Moses, the order has arrived.", "The order has arrived."),
    ("Hello Moses!", ""),
    ("नमस्ते, Moses! हमारे पास यह है।", "हमारे पास यह है।"),
    ("مرحبا، Moses! الطلب جاهز.", "الطلب جاهز."),
    ("Hello, we can ship tomorrow.", "We can ship tomorrow."),
    ("Happy New Year, Moses! We have eight trays.", "We have eight trays."),
    ("We have silver trays. Good morning to you as well.", "We have silver trays. Good morning to you as well."),
    ("Good morning delivery is available.", "Good morning delivery is available."),
])
def test_replacing_the_salutation_preserves_substantive_answer(reply, expected):
    assert seasonal.without_opening(reply, "Moses") == expected


def test_time_is_timezone_aware():
    assert seasonal.active(datetime(2027, 1, 15, 17, tzinfo=timezone.utc))
