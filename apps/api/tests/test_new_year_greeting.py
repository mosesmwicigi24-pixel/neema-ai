import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
    ("Pastor Dr. ADE ADEYEMI 🔥", "Pastor Doctor Ade"), ("Spirit", ""),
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


@pytest.mark.parametrize(("saved", "expected"), [
    ("tl", "tl"), ("fil-PH", "tl"), ("ES_mx", "es"), ("id", "id"),
    ("sw", "sw"), ("fr", "fr"), ("zh", "zh"),
])
def test_established_preference_survives_english_detection(saved, expected, monkeypatch):
    person = SimpleNamespace(state={"contact_preferences": {"language": saved}})
    reader = AsyncMock()
    monkeypatch.setattr(seasonal.customer_state, "note_llm", reader)
    assert asyncio.run(seasonal.preferred_language(person, "Please quote silver trays", "Certainly.")) == expected
    reader.assert_not_called()


def test_new_customer_uses_existing_language_reader(monkeypatch):
    reader = object()
    note = AsyncMock(return_value={"language": "tl"})
    monkeypatch.setattr(seasonal.customer_state, "note_llm", lambda: reader)
    monkeypatch.setattr(seasonal.customer_state, "note", note)
    person = SimpleNamespace(state={})
    inbound = "Magkano po ang tray?"
    reply = "Maari ko pong ibigay ang presyo."
    assert asyncio.run(seasonal.preferred_language(person, inbound, reply)) == "tl"
    note.assert_awaited_once_with(reader, [], inbound, reply)


@pytest.mark.parametrize(("inbound", "reply", "expected"), [
    ("Can I order a tray?", "Yes, we have trays.", "en"),
    ("Magkano po ito?", "Salamat po.", "tl"),
    ("Magkano po ang price?", "Salamat po.", "tl"),
    ("Habari, nataka kasoki", "Kasoki tunazo", "sw"),
    ("Bonjour, combien coûte la chasuble ?", "We have the item.", None),
    ("Ok", "Yes", None),
])
def test_language_reader_failure_does_not_force_english(inbound, reply, expected, monkeypatch):
    monkeypatch.setattr(seasonal.customer_state, "note_llm", object)
    monkeypatch.setattr(seasonal.customer_state, "note", AsyncMock(side_effect=TimeoutError))
    person = SimpleNamespace(state={})
    assert asyncio.run(seasonal.preferred_language(person, inbound, reply)) == expected


def test_tagalog_and_other_recent_languages_have_localized_greetings():
    assert seasonal.greeting("tl", "Maria").startswith("Maligaya at pinagpalang Bagong Taon 2027, Maria!")
    assert seasonal.greeting("es", "Maria").startswith("Feliz y bendecido Año Nuevo 2027, Maria!")
    assert seasonal.greeting("id", "Maria").startswith("Selamat Tahun Baru 2027 yang penuh berkat, Maria!")
    for language, (opening, blessing) in seasonal._WORDING.items():
        assert seasonal.greeting(language, "Maria") == f"{opening}, Maria! {blessing}"
        assert language == "en" or opening != seasonal._WORDING["en"][0]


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


def test_current_reliable_language_and_explicit_request_override_stale_preference():
    person = SimpleNamespace(state={"contact_preferences": {"language": "en"}})
    assert asyncio.run(seasonal.preferred_language(person, "Bonjour, combien coûte la chasuble ?", "Merci.")) == "fr"
    person.state["contact_preferences"]["language"] = "fr"
    assert asyncio.run(seasonal.preferred_language(person, "Please reply in English.", "Of course.")) == "en"
    assert seasonal.customer_state.select_reply_language("Ok", "fr-CA") == "fr"
    assert seasonal.customer_state.select_reply_language("Magkano po ang tray?", "en") == "tl"


def test_decorations_do_not_mix_reliably_detected_reply_languages():
    assert seasonal.customer_state.decoration_language_matches("Nous avons ces plateaux en stock.", "fr")
    assert seasonal.customer_state.decoration_language_matches("Mayroon po kaming tray.", "tl")
    assert not seasonal.customer_state.decoration_language_matches("We have this tray and can send it to you tomorrow.", "fr")
    assert not seasonal.customer_state.decoration_language_matches("Bonjour, combien coûte la chasuble ?", "en")


@pytest.mark.parametrize(("language_request", "saved", "expected"), [
    ("Répondez-moi en anglais, s'il vous plaît.", "fr", "en"),
    ("Responda en español, por favor.", "en", "es"),
    ("Jibu kwa Kiswahili", "en", "sw"),
    ("Responda em português", "en", "pt"),
])
def test_explicit_language_request_in_the_customers_language(language_request, saved, expected):
    assert seasonal.customer_state.select_reply_language(language_request, saved) == expected
