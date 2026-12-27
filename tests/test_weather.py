"""Tests for the weather entity and the coordinator."""
import pytest

from homeassistant.components.weather import DATA_COMPONENT

from .conftest import api, date, make_day

ENTITY = "weather.test"


async def forecast(hass, kind):
    """Return a forecast through the Home Assistant action."""
    answer = await hass.services.async_call(
        "weather",
        "get_forecasts",
        {"entity_id": ENTITY, "type": kind},
        blocking=True,
        return_response=True,
    )
    return answer[ENTITY]["forecast"]


async def test_normal_use(hass, setup_entry) -> None:
    entry = await setup_entry()
    state = hass.states.get(ENTITY)
    assert state.state == "partlycloudy"
    assert state.attributes["temperature"] == 22  # 12:00
    assert state.attributes["wind_speed"] == 22.22  # 12 kn
    assert [d["temperature"] for d in await forecast(hass, "daily")] == [9, 9]
    assert len(await forecast(hass, "hourly")) == 12 + 24
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("symbol", "night", "condition", "log"),
    [
        ("81", 0, "rainy", None),
        ("1", 0, "sunny", None),
        ("1", 1, "clear-night", None),
        ("46", 0, "pouring", "only a guess"),
        ("99", 0, "unknown", "Unmapped 3BMeteo weather symbol 99"),
    ],
)
async def test_symbols(
    hass, fake_api, setup_entry, caplog, symbol, night, condition, log
) -> None:
    """Unmapped and guessed symbols are logged once, with date, hour and data."""
    fake_api.set_hours(id_simbolo=symbol, notte=night)
    await setup_entry()
    await forecast(hass, "hourly")
    assert hass.states.get(ENTITY).state == condition

    logged = [r.getMessage() for r in caplog.records if "weather symbol" in r.message]
    if log is None:
        assert not logged
    else:
        assert len(logged) == 1
        assert log in logged[0]
        assert "2026-12-26 12:00" in logged[0]
        assert "'temperatura': {'gradi': 22}" in logged[0]


@pytest.mark.parametrize("speed", [0, "0"])
async def test_no_wind(hass, fake_api, setup_entry, speed) -> None:
    """Zero wind is not replaced by the daily average."""
    fake_api.set_hours(vento={"intensita": speed, "direzione": "N"})
    await setup_entry()
    assert hass.states.get(ENTITY).attributes["wind_speed"] == 0


@pytest.mark.parametrize(
    ("speed", "gust", "shown_speed", "shown_gust"),
    [("1.1", 2.4, 2, 4), ("0.7", 1.9, 1, 4), ("1.8", 3.7, 3, 7), ("2.1", 3.9, 4, 7)],
)
async def test_wind_is_in_knots(
    hass, fake_api, setup_entry, speed, gust, shown_speed, shown_gust
) -> None:
    """Real API values, with the km/h shown by the 3BMeteo app for the same hour."""
    wind = {"direzione": "SSE", "intensita": speed}
    fake_api.set_hours(vento=wind, raffica=gust)
    fake_api.days[0]["tempo_medio"]["vento"] = wind
    await setup_entry()

    attributes = hass.states.get(ENTITY).attributes
    assert attributes["wind_speed_unit"] == "km/h"
    assert round(attributes["wind_speed"]) == shown_speed
    assert round(attributes["wind_gust_speed"]) == shown_gust
    for kind in ("daily", "hourly"):
        assert round((await forecast(hass, kind))[0]["wind_speed"]) == shown_speed


async def test_forecast_pushed_to_open_dashboards(hass, fake_api, setup_entry) -> None:
    entry = await setup_entry()
    entity = hass.data[DATA_COMPONENT].get_entity(ENTITY)
    received = []
    unsubscribe = entity.async_subscribe_forecast("daily", received.append)

    fake_api.days[0]["tempo_medio"]["t_max"] = 25
    await hass.data["3bmeteo"][entry.entry_id].async_refresh()
    await hass.async_block_till_done()
    unsubscribe()
    assert [f[0]["temperature"] for f in received] == [25]


async def test_day_without_data(hass, fake_api, setup_entry) -> None:
    """A day without data is skipped, the others are kept."""
    fake_api.days.insert(1, {"data": date(1), "tempo_medio": None})
    await setup_entry()
    assert len(await forecast(hass, "daily")) == 2


async def test_yesterday_is_dropped(hass, fake_api, setup_entry) -> None:
    fake_api.hourly_error = api.TrBMeteoApiError("down")
    fake_api.days.insert(0, make_day(date(-1), t_min=-20, t_max=-20))
    await setup_entry()
    assert len(await forecast(hass, "daily")) == 2
    assert hass.states.get(ENTITY).attributes["temperature"] == 5


async def test_hours_as_text(hass, fake_api, setup_entry) -> None:
    """Hours sent as text are read, unusable ones are skipped."""
    for day in fake_api.hourly["localita"]["previsione_giorno"]:
        for hour in day["previsione_oraria"]:
            hour["ora"] = str(hour["ora"])
    today = fake_api.hourly["localita"]["previsione_giorno"][0]["previsione_oraria"]
    today[23]["ora"] = "24"
    today[22]["ora"] = None
    await setup_entry()
    assert hass.states.get(ENTITY).attributes["temperature"] == 22
    assert len(await forecast(hass, "hourly")) == 10 + 24


async def test_hourly_failure_is_logged_once(
    hass, fake_api, setup_entry, caplog
) -> None:
    fake_api.hourly_error = api.TrBMeteoApiError("down")
    entry = await setup_entry()
    coordinator = hass.data["3bmeteo"][entry.entry_id]
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert caplog.text.count("Failed to fetch hourly forecast") == 1
    assert hass.states.get(ENTITY).state == "partlycloudy"

    fake_api.hourly_error = None
    await coordinator.async_refresh()
    assert caplog.text.count("Hourly forecast is available again") == 1
    assert hass.states.get(ENTITY).attributes["temperature"] == 22


@pytest.mark.parametrize("answer", [{"localita": None}, {}, [], None])
async def test_answer_without_location(hass, fake_api, setup_entry, answer) -> None:
    entry = await setup_entry()
    fake_api.home = answer
    coordinator = hass.data["3bmeteo"][entry.entry_id]
    await coordinator.async_refresh()
    assert coordinator.last_update_success is False
    assert "missing localita" in str(coordinator.last_exception)
