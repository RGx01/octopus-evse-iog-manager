"""
Behaviour of the coordinator's state machine and its writes to Octopus.

Home Assistant isn't installed for this suite (see conftest.py), so the handful
of names coordinator.py imports from it are stubbed while the module loads. The
stubs carry no behaviour of their own beyond a settable clock; what is under test
is this project's code.
"""
from __future__ import annotations

import asyncio
import importlib
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

_COMPONENT = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "octopus_evse_iog_manager"
)
_PACKAGE = "iog_under_test"
TARGET = "number.octopus_energy_00000000_intelligent_charge_target"
READY_BY = "select.octopus_energy_00000000_intelligent_target_time"


class _Clock:
    now = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)


class _UpdateCoordinator:
    def __init__(self, hass, logger, name, update_interval):
        self.hass = hass

    async def async_request_refresh(self):
        pass


class _Store:
    """Shares one dict of saved data per fake hass, as a real restart would."""

    def __init__(self, hass, version, key):
        self._saved, self._key = hass.saved, key

    async def async_load(self):
        return self._saved.get(self._key)

    async def async_save(self, data):
        self._saved[self._key] = data

    def async_delay_save(self, data_func, delay):
        self._saved[self._key] = data_func()


def _stub_modules() -> dict[str, types.ModuleType]:
    def module(name, **attrs):
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        return mod

    dt = module(
        "homeassistant.util.dt",
        utcnow=lambda: _Clock.now,
        now=lambda: _Clock.now,
        parse_datetime=datetime.fromisoformat,
    )
    package = module(_PACKAGE)
    package.__path__ = [str(_COMPONENT)]
    mods = [
        package,
        module("homeassistant"),
        module("homeassistant.components"),
        module("homeassistant.components.number", DOMAIN="number", SERVICE_SET_VALUE="set_value"),
        module("homeassistant.const", ATTR_ENTITY_ID="entity_id", STATE_UNAVAILABLE="unavailable"),
        module("homeassistant.core", HomeAssistant=object, callback=lambda f: f),
        module("homeassistant.exceptions", HomeAssistantError=type("HomeAssistantError", (Exception,), {})),
        module("homeassistant.util", dt=dt),
        dt,
        module("homeassistant.helpers"),
        module("homeassistant.helpers.dispatcher", async_dispatcher_send=lambda *a: None),
        module("homeassistant.helpers.storage", Store=_Store),
        module(
            "homeassistant.helpers.update_coordinator",
            DataUpdateCoordinator=_UpdateCoordinator,
            UpdateFailed=type("UpdateFailed", (Exception,), {}),
        ),
    ]
    return {m.__name__: m for m in mods}


@pytest.fixture
def coordinator_cls(monkeypatch):
    for name, mod in _stub_modules().items():
        monkeypatch.setitem(sys.modules, name, mod)
    for sub in ("calculations", "const", "coordinator"):
        monkeypatch.delitem(sys.modules, f"{_PACKAGE}.{sub}", raising=False)
    monkeypatch.setattr(_Clock, "now", _Clock.now)
    yield importlib.import_module(f"{_PACKAGE}.coordinator").OctopusIOGCoordinator
    for sub in ("calculations", "const", "coordinator"):
        sys.modules.pop(f"{_PACKAGE}.{sub}", None)


class FakeHass:
    """States, the number.set_value service, and what was saved to disk."""

    def __init__(self):
        self.saved: dict = {}
        self.writes: list[int] = []
        self.attempts = 0
        self.error: Exception | None = None
        self.during_write = None
        self._states: dict = {}
        self.set(TARGET, "80", min=5)
        self.states = types.SimpleNamespace(
            get=self._states.get,
            async_all=lambda domain: [
                s for e, s in self._states.items() if e.startswith(domain + ".")
            ],
        )
        self.services = types.SimpleNamespace(async_call=self._call)

    def set(self, entity_id, state, **attributes):
        self._states[entity_id] = types.SimpleNamespace(
            entity_id=entity_id, state=state, attributes=attributes
        )

    def remove(self, entity_id):
        self._states.pop(entity_id)

    def async_create_task(self, coro):
        coro.close()

    async def _call(self, domain, service, data, blocking):
        assert (domain, service, blocking) == ("number", "set_value", True)
        self.attempts += 1
        if self.during_write:
            self.during_write()
        if self.error:
            raise self.error
        self.writes.append(data["value"])


class Rig:
    """One coordinator, driven the way __init__.py and the entities drive it."""

    def __init__(self, cls, hass, vehicles, desired=None, manual=None, plugged=None, **config):
        self.hass = hass
        self._desired = desired or {}
        self._manual = manual or {}
        self._plugged = plugged or {}
        self.c = cls(
            hass,
            {"vehicles": vehicles, "registered_battery_kwh": 50, "dry_run": False, **config},
            "entry",
        )

    def start(self):
        asyncio.run(self.c.async_load_session_state())
        self.data = self.poll()
        for name, value in self._desired.items():
            self.c.set_desired_soc(name, value)
        for name, value in self._manual.items():
            self.c.set_manual_soc(name, value)
        for name, value in self._plugged.items():
            self.c.seed_manual_plugged_in(name, value)
        # Absent before 1.5.0, so the suite can be run against the old code.
        getattr(self.c, "async_entities_restored", lambda: None)()
        self.poll()
        return self

    def poll(self):
        self.data = asyncio.run(self.c._async_update_data())
        return self.data

    def wait(self, **delta):
        _Clock.now += timedelta(**delta)
        return self.poll()

    def state(self, name="A"):
        return self.c.get_session_state(name)


def sensor_car(name="A", plug=True):
    car = {"vehicle_name": name, "vehicle_battery_kwh": 50, "vehicle_soc_sensor": f"sensor.{name}"}
    if plug:
        car["vehicle_plug_sensor"] = f"binary_sensor.{name}"
    return car


def located_car(name="A"):
    """A car whose integration also gives its location."""
    return {**sensor_car(name), "vehicle_location_sensor": f"device_tracker.{name}"}


def manual_car(name="A"):
    return {"vehicle_name": name, "vehicle_battery_kwh": 50}


@pytest.fixture
def hass():
    return FakeHass()


@pytest.fixture
def plugged_in(coordinator_cls, hass):
    """A sensor car at 40% wanting 80%, plugged in, with the delay not yet over."""
    hass.set("sensor.A", "40")
    hass.set("binary_sensor.A", "on")
    return Rig(coordinator_cls, hass, [sensor_car()], desired={"A": 80}).start()


def test_writes_once_per_session(plugged_in, hass):
    """Guard: passes on 1.4.4 too."""
    plugged_in.wait(minutes=11)
    plugged_in.wait(minutes=11)
    assert hass.writes == [40]
    assert plugged_in.state() == "target_set"


class TestManualSocUsesCurrentValues:
    def test_plug_in_without_recalculate(self, coordinator_cls, hass):
        rig = Rig(
            coordinator_cls, hass, [manual_car("A"), manual_car("B")],
            desired={"A": 80}, manual={"A": 40},
        ).start()
        rig.c.set_manual_soc("A", 60)
        rig.c.set_manual_plugged_in("A", True)
        rig.poll()
        data = rig.wait(minutes=11)
        assert hass.writes == [20]
        assert data["vehicle_summaries"][0]["would_be_target"] == 20


class TestDryRun:
    def test_going_live_then_recalculate_writes(self, coordinator_cls, hass):
        args = dict(desired={"A": 80}, manual={"A": 40})
        dry = Rig(coordinator_cls, hass, [manual_car()], dry_run=True, **args).start()
        dry.c.request_recalculate("A")
        dry.poll()
        assert hass.writes == []

        live = Rig(coordinator_cls, hass, [manual_car()], **args).start()
        live.c.request_recalculate("A")
        live.poll()
        assert hass.writes == [40]

    def test_recalculate_writes_an_unchanged_target_again(self, plugged_in, hass):
        """The target may have been changed in the Octopus app since."""
        plugged_in.wait(minutes=11)
        plugged_in.c.request_recalculate("A")
        plugged_in.wait(minutes=11)
        assert hass.writes == [40, 40]


class TestFailedWrite:
    def test_backs_off_then_succeeds(self, plugged_in, hass):
        hass.error = Exception("Failed - Unable to update. See logs for more details.")
        data = plugged_in.wait(minutes=11)
        assert (hass.attempts, plugged_in.state()) == (1, "waiting")
        assert data["reason"] == "write_retrying"

        plugged_in.wait(seconds=30)
        assert hass.attempts == 1
        plugged_in.wait(seconds=30)
        assert hass.attempts == 2
        plugged_in.wait(seconds=90)
        assert hass.attempts == 2

        hass.error = None
        data = plugged_in.wait(seconds=30)
        assert hass.writes == [40]
        assert plugged_in.state() == "target_set"
        assert data["reason"] == "ok"
        plugged_in.wait(hours=1)
        assert hass.writes == [40]

    def test_retry_uses_the_soc_of_the_moment(self, plugged_in, hass):
        hass.error = Exception("no")
        plugged_in.wait(minutes=11)
        hass.error = None
        hass.set("sensor.A", "50")
        plugged_in.wait(minutes=1)
        assert hass.writes == [30]

    def test_missing_entity_is_retried(self, plugged_in, hass):
        hass.remove(TARGET)
        plugged_in.wait(minutes=11)
        assert plugged_in.state() == "waiting"
        hass.set(TARGET, "80", min=5)
        plugged_in.wait(minutes=1)
        assert hass.writes == [40]

    def test_unavailable_entity_is_not_a_success(self, plugged_in, hass):
        hass.set(TARGET, "unavailable")
        plugged_in.wait(minutes=11)
        assert (hass.attempts, plugged_in.state()) == (0, "waiting")

    def test_unplugging_ends_the_retries(self, plugged_in, hass):
        hass.error = Exception("no")
        plugged_in.wait(minutes=11)
        hass.set("binary_sensor.A", "off")
        plugged_in.wait(hours=1)
        assert (hass.attempts, plugged_in.state()) == (1, "idle")

    def test_recalculate_does_not_wait_for_the_back_off(self, coordinator_cls, hass):
        rig = Rig(coordinator_cls, hass, [manual_car()], desired={"A": 80}, manual={"A": 40}).start()
        hass.error = Exception("no")
        rig.c.request_recalculate("A")
        rig.poll()
        hass.error = None
        rig.c.request_recalculate("A")
        rig.poll()
        assert hass.writes == [40]

    def test_a_restart_tries_again(self, plugged_in, hass, coordinator_cls):
        hass.error = Exception("no")
        plugged_in.wait(minutes=11)
        hass.error = None
        Rig(coordinator_cls, hass, [sensor_car()], desired={"A": 80}).start()
        assert hass.writes == [40]

    def test_recalculate_during_a_write_is_kept(self, plugged_in, hass):
        """Guard: passes on 1.4.4 too."""
        def press():
            hass.during_write = None
            plugged_in.c.request_recalculate("A")

        hass.during_write = press
        plugged_in.wait(minutes=11)
        assert plugged_in.state() == "waiting"


class TestRestart:
    def test_waits_for_the_desired_soc_to_be_restored(self, plugged_in, hass, coordinator_cls):
        _Clock.now += timedelta(minutes=11)
        Rig(coordinator_cls, hass, [sensor_car()], desired={"A": 80}).start()
        assert hass.writes == [40]

    def test_manual_plug_session_survives(self, coordinator_cls, hass):
        cars = [manual_car("A"), manual_car("B")]
        args = dict(desired={"A": 80}, manual={"A": 40}, plugged={"A": True})
        first = Rig(coordinator_cls, hass, cars, **args).start()
        first.wait(minutes=11)
        assert first.state() == "target_set"
        second = Rig(coordinator_cls, hass, cars, **args).start()
        assert second.state() == "target_set"


def test_respects_an_older_integrations_minimum(plugged_in, hass):
    """
    Octopus Energy integrations before August 2026 refuse anything under 10%.
    Guard: passes on 1.4.4 too, whose own minimum was 10%.
    """
    hass.set(TARGET, "80", min=10)
    hass.set("sensor.A", "77")
    plugged_in.wait(minutes=11)
    assert hass.writes == [10]


def report(hass, name="A", soc=None, plug=None, location=None):
    """The car reports in, with whatever changed."""
    if soc is not None:
        hass.set(f"sensor.{name}", str(soc))
    if plug is not None:
        hass.set(f"binary_sensor.{name}", plug)
    if location is not None:
        hass.set(f"device_tracker.{name}", location)


class TestPluggedInAwayFromHome:
    @pytest.fixture
    def two_cars(self, coordinator_cls, hass):
        """B is charging at home with its target written; A has a location, B hasn't."""
        report(hass, "A", soc=40, plug="off", location="not_home")
        hass.set("sensor.B", "50")
        hass.set("binary_sensor.B", "on")
        rig = Rig(
            coordinator_cls, hass, [located_car("A"), sensor_car("B")],
            desired={"A": 80, "B": 80},
        ).start()
        rig.wait(minutes=11)
        assert hass.writes == [30]
        return rig

    @pytest.mark.parametrize("place", ["not_home", "away", "Work", "Derby", "unknown", "unavailable"])
    def test_leaves_the_car_at_home_alone(self, two_cars, hass, place):
        report(hass, "A", plug="on", location=place)
        two_cars.poll()
        two_cars.wait(hours=2)
        assert hass.writes == [30]
        assert two_cars.state("B") == "target_set"
        assert two_cars.state("A") == "idle"

    def test_takes_over_once_plugged_in_at_home(self, two_cars, hass):
        """Guard: passes on 1.4.4 too."""
        report(hass, "A", plug="on", location="not_home")
        two_cars.wait(hours=2)
        report(hass, "A", plug="off")
        hass.set("binary_sensor.B", "off")
        two_cars.wait(hours=1)
        report(hass, "A", plug="on", location="home")
        two_cars.poll()
        two_cars.wait(minutes=11)
        assert hass.writes == [30, 40]

    def test_location_that_follows_the_plug_by_a_minute(self, two_cars, hass):
        """Guard: the plug is often reported before the location catches up."""
        hass.set("binary_sensor.B", "off")
        report(hass, "A", plug="on", location="not_home")
        two_cars.poll()
        hass.set("device_tracker.A", "home")
        two_cars.wait(minutes=1)
        two_cars.wait(minutes=11)
        assert hass.writes == [30, 40]


class TestLocationDuringASession:
    @pytest.fixture
    def rig(self, coordinator_cls, hass):
        report(hass, soc=40, plug="on", location="home")
        return Rig(coordinator_cls, hass, [located_car()], desired={"A": 80}).start()

    def test_drifting_after_the_write_changes_nothing(self, rig, hass):
        """Guard: passes before location was added."""
        rig.wait(minutes=11)
        for place in ("not_home", "home", "unavailable", "home"):
            hass.set("device_tracker.A", place)
            rig.wait(minutes=11)
        assert hass.writes == [40]
        assert rig.state() == "target_set"

    def test_unknown_before_the_write_waits(self, rig, hass):
        hass.set("device_tracker.A", "unavailable")
        rig.wait(hours=2)
        assert (hass.writes, rig.state()) == ([], "waiting")
        hass.set("device_tracker.A", "home")
        rig.poll()
        assert hass.writes == [40]

    def test_recalculate_while_away_does_not_write(self, rig, hass):
        report(hass, plug="on", location="not_home")
        rig.poll()
        rig.c.request_recalculate("A")
        rig.wait(minutes=11)
        assert hass.writes == []


class TestLastKnownSoc:
    def test_used_at_the_configured_delay(self, plugged_in, hass):
        hass.set("sensor.A", "unavailable")
        plugged_in.wait(minutes=9)
        assert hass.writes == []
        data = plugged_in.wait(minutes=1)
        assert hass.writes == [40]
        assert data["vehicle_summaries"][0]["soc_source"] == "last_known"

    def test_survives_a_restart(self, plugged_in, hass, coordinator_cls):
        hass.set("sensor.A", "unavailable")
        again = Rig(coordinator_cls, hass, [sensor_car()], desired={"A": 80}).start()
        again.wait(minutes=11)
        assert hass.writes == [40]

    def test_a_later_reading_does_not_rewrite_the_target(self, plugged_in, hass):
        """Guard: written once per session, by decision."""
        plugged_in.wait(minutes=11)
        hass.set("sensor.A", "20")
        plugged_in.wait(hours=1)
        assert hass.writes == [40]

    def test_never_seen_is_never_written(self, coordinator_cls, hass):
        """Guard: passes on 1.4.4 too."""
        hass.set("sensor.A", "unavailable")
        hass.set("binary_sensor.A", "on")
        rig = Rig(coordinator_cls, hass, [sensor_car()]).start()
        rig.wait(hours=5)
        assert hass.writes == []


class TestManualSwitchForASleepingCar:
    """A is asleep: plugged in at home, but its sensors still say otherwise."""

    @pytest.fixture
    def rig(self, coordinator_cls, hass):
        report(hass, soc=40, plug="off", location="home")
        hass.set("sensor.B", "50")
        hass.set("binary_sensor.B", "off")
        rig = Rig(
            coordinator_cls, hass, [located_car("A"), sensor_car("B")],
            desired={"A": 80, "B": 80},
        ).start()
        rig.c.set_manual_plugged_in("A", True)
        rig.poll()
        return rig

    def on(self, rig):
        return rig.c.get_manual_plugged_in("A")

    def test_writes_from_the_last_soc(self, rig, hass):
        rig.wait(minutes=11)
        rig.wait(hours=8)
        assert hass.writes == [40]
        assert self.on(rig)

    @pytest.mark.parametrize("place", ["not_home", "unavailable"])
    def test_overrides_the_location(self, rig, hass, place):
        rig.c.set_manual_plugged_in("A", False)
        hass.set("device_tracker.A", place)
        rig.poll()
        rig.c.set_manual_plugged_in("A", True)
        rig.poll()
        rig.wait(minutes=11)
        assert hass.writes == [40]

    def test_ends_when_the_car_wakes_and_is_then_unplugged(self, rig, hass):
        rig.wait(minutes=11)
        report(hass, plug="on")
        rig.wait(minutes=1)
        assert self.on(rig)
        report(hass, plug="off")
        rig.wait(minutes=1)
        assert not self.on(rig)
        assert rig.state() == "idle"

    def test_ends_when_the_car_leaves(self, rig, hass):
        rig.wait(minutes=11)
        report(hass, location="not_home")
        rig.wait(minutes=1)
        assert not self.on(rig)
        assert rig.state() == "idle"

    def test_ends_when_another_car_is_plugged_in(self, rig, hass):
        rig.wait(minutes=11)
        report(hass, "B", plug="on")
        rig.wait(minutes=1)
        rig.wait(minutes=11)
        assert not self.on(rig)
        assert hass.writes == [40, 30]

    def test_a_dropout_does_not_end_it(self, rig, hass):
        report(hass, plug="on")
        rig.poll()
        report(hass, plug="unavailable", location="unavailable")
        rig.poll()
        assert self.on(rig)

    def test_unplugged_during_a_restart(self, rig, hass, coordinator_cls):
        report(hass, plug="on")
        rig.poll()
        report(hass, plug="off")
        again = Rig(
            coordinator_cls, hass, [located_car("A"), sensor_car("B")],
            desired={"A": 80, "B": 80}, plugged={"A": True},
        ).start()
        assert not self.on(again)


class TestLatestPlugInWins:
    @pytest.fixture
    def cars(self):
        return [sensor_car("A"), sensor_car("B")]

    @pytest.fixture
    def rig(self, coordinator_cls, hass, cars):
        """A still says plugged in from earlier; B plugged in since and is done."""
        for name, plug in (("A", "on"), ("B", "off")):
            hass.set(f"sensor.{name}", "50")
            hass.set(f"binary_sensor.{name}", plug)
        rig = Rig(coordinator_cls, hass, cars, desired={"A": 100, "B": 80}).start()
        rig.wait(minutes=11)
        hass.set("binary_sensor.B", "on")
        rig.poll()
        rig.wait(minutes=11)
        assert hass.writes == [50, 30]
        return rig

    def test_after_a_restart(self, rig, hass, coordinator_cls, cars):
        again = Rig(coordinator_cls, hass, cars, desired={"A": 100, "B": 80}).start()
        again.wait(minutes=11)
        assert hass.writes == [50, 30]

    def test_after_the_other_car_drops_out(self, rig, hass):
        hass.set("binary_sensor.A", "unavailable")
        rig.wait(minutes=1)
        hass.set("binary_sensor.A", "on")
        rig.wait(minutes=1)
        rig.wait(minutes=11)
        assert hass.writes == [50, 30]


class TestCalendar:
    """The clock starts at 18:00 on Thursday 1 January 2026."""

    @pytest.fixture
    def rig(self, plugged_in, hass):
        hass.set(READY_BY, "06:00")
        for day, soc in (("thursday", 50), ("friday", 70), ("saturday", 90)):
            plugged_in.c.set_calendar_soc("A", day, soc)
        plugged_in.c.set_desired_soc_mode("A", "calendar")
        return plugged_in

    def test_evening_plug_in_uses_tomorrow(self, rig, hass):
        data = rig.wait(minutes=11)
        assert hass.writes == [30]
        assert data["vehicle_summaries"][0]["desired_soc_source"] == "friday"

    def test_flat_ignores_the_calendar(self, rig, hass):
        rig.c.set_desired_soc_mode("A", "flat")
        rig.wait(minutes=11)
        assert hass.writes == [40]

    def test_a_day_not_set_is_100(self, rig, hass):
        hass.set("binary_sensor.A", "off")
        rig.wait(days=2)
        hass.set("binary_sensor.A", "on")
        rig.poll()
        data = rig.wait(minutes=11)
        assert data["vehicle_summaries"][0]["desired_soc_source"] == "sunday"
        assert hass.writes == [60]

    def test_soc_above_the_day_writes_the_minimum(self, rig, hass):
        hass.set("sensor.A", "85")
        rig.wait(minutes=11)
        assert hass.writes == [5]

    def test_the_next_day_does_not_rewrite_the_target(self, rig, hass):
        """Once per session, however many days the car stays plugged in."""
        rig.wait(minutes=11)
        rig.wait(days=1)
        assert hass.writes == [30]

    def test_unknown_ready_by_time(self, rig, hass):
        hass.set(READY_BY, "unavailable")
        rig.wait(minutes=11)
        assert hass.writes == [30]
