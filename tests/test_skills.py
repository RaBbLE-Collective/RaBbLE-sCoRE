"""server/skills.py: timers, weather and lookups, with the outside services faked."""

import asyncio

import pytest

import skills


@pytest.fixture(autouse=True)
def on_a_node(monkeypatch):
    """Every skill on, as on a home node; the cloud tests below change this."""
    monkeypatch.setenv("SCORE_NODE", "1")
    monkeypatch.setenv("NODE_SKILLS", "on")


@pytest.mark.parametrize("text,seconds", [
    ("set a timer for 5 minutes", 300), ("set a ten minute timer", 600), ("timer for 90 seconds", 90),
    ("an hour and a half timer", 5400), ("half an hour timer", 1800), ("set a timer", 0),
])
def test_durations(text, seconds):
    assert skills.duration_s(text) == seconds


def test_a_timer_is_set_reported_rung_and_cancelled(monkeypatch):
    rung = []

    async def ring(message):
        rung.append(message)
    monkeypatch.setattr(skills, "ring", ring)

    async def run():
        assert "Timer set for 10 minutes" in (await skills.handle("Set a timer for ten minutes.", "d")).say
        assert "left" in (await skills.handle("how long is left on the timer?", "d")).say
        assert (await skills.handle("cancel the timer", "d")).say == "Timer cancelled."
        assert (await skills.handle("is there a timer?", "d")).say == "No timer is running."
        skills.timer("set a timer for 1 second", "d")
        await asyncio.sleep(1.2)   # seconds: past the one-second timer
    asyncio.run(run())
    assert rung == ["Your timer for 1 second is done."]


def test_weather_says_now_and_today(monkeypatch):
    async def get(url, params):
        if "geocoding" in url:
            return {"results": [{"name": "London", "latitude": 51.5, "longitude": -0.1}]}
        return {"current": {"temperature_2m": 50.4, "weather_code": 61},
                "daily": {"temperature_2m_max": [55, 60], "temperature_2m_min": [41, 45],
                          "precipitation_probability_max": [80, 10]}}
    monkeypatch.setattr(skills, "_get", get)
    now = asyncio.run(skills.handle("What's the weather in London?", "d")).say
    assert "50 degrees and raining" in now and "80 percent" in now
    assert "Tomorrow in London: a high of 60" in asyncio.run(skills.handle("weather in London tomorrow", "d")).say


def test_weather_without_a_town_asks_and_sends_nothing(monkeypatch):
    monkeypatch.delenv("NODE_TOWN", raising=False)

    async def get(url, params):
        raise AssertionError("nothing should be sent")
    monkeypatch.setattr(skills, "_get", get)
    assert "Which town" in asyncio.run(skills.handle("what's the weather", "d")).say


WIKIPEDIA = {"query": {"pages": {"1": {"title": "Heron", "extract": "Herons are birds."}}}}


def test_a_search_gives_the_model_web_results(monkeypatch):
    async def post(url, body):
        return {"data": {"web": [{"title": "Heron diet", "description": "Herons eat fish."}]}}
    monkeypatch.setattr(skills, "_post", post)
    found = asyncio.run(skills.handle("Search for what herons eat.", "d"))
    assert "Herons eat fish." in found.context and not found.say


@pytest.mark.parametrize("choice", ["firecrawl", "wikipedia"])
def test_wikipedia_answers_when_the_web_search_cannot(monkeypatch, choice):
    async def post(url, body):
        assert choice == "firecrawl", "nothing goes to Firecrawl when Wikipedia is chosen"
        raise skills.httpx.ConnectError("refused")

    async def get(url, params):
        return WIKIPEDIA
    monkeypatch.setenv("NODE_SEARCH", choice)
    monkeypatch.setattr(skills, "_post", post)
    monkeypatch.setattr(skills, "_get", get)
    assert "Herons are birds." in asyncio.run(skills.handle("Look up herons.", "d")).context


def test_ordinary_talk_is_left_alone():
    assert asyncio.run(skills.handle("What is the capital of France?", "d")) == skills.NOTHING


@pytest.mark.parametrize("text,said", [
    ("set a timer for five seconds", "can't set timers"),
    ("search for herons", "can't search the web"),
])
def test_the_cloud_refuses_what_it_cannot_do(monkeypatch, text, said):
    monkeypatch.delenv("SCORE_NODE")
    monkeypatch.delenv("CLOUD_SKILLS", raising=False)
    assert said in asyncio.run(skills.handle(text, "d")).say
    assert skills.abilities() == {"weather"}


def test_a_node_with_skills_off_says_so(monkeypatch):
    monkeypatch.setenv("NODE_SKILLS", "off")
    assert "can't check the weather" in asyncio.run(skills.handle("what's the weather", "d")).say
