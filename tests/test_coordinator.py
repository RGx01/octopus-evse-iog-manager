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


class TestUnplugAfterADropout:
    """A car's first reports after it has been offline may be wrong."""

    @pytest.fixture
    def rig(self, plugged_in, hass):
        """Target written from 40%, then offline for two hours of charging."""
        plugged_in.wait(minutes=11)
        assert hass.writes == [40]
        report(hass, soc="unavailable", plug="unavailable")
        plugged_in.wait(hours=2)
        return plugged_in

    def test_a_brief_one_is_ignored(self, rig, hass):
        report(hass, soc=65, plug="off")
        data = rig.wait(seconds=30)
        assert data["connected_vehicle"]["name"] == "A"
        rig.wait(minutes=8)
        hass.set("binary_sensor.A", "on")
        rig.wait(minutes=1)
        rig.wait(minutes=11)
        assert (hass.writes, rig.state()) == ([40], "target_set")

    def test_each_dropout_starts_the_count_again(self, rig, hass):
        for _ in range(3):
            report(hass, plug="off")
            rig.wait(minutes=1)
            rig.wait(minutes=8)
            report(hass, plug="unavailable")
            rig.wait(minutes=1)
        assert rig.state() == "target_set"

    def test_one_that_lasts_is_real(self, rig, hass):
        """Guard: the session does still end, and the next plug-in is a new one."""
        report(hass, soc=65, plug="off")
        rig.wait(minutes=1)
        rig.wait(minutes=10)
        assert rig.state() == "idle"
        report(hass, plug="on")
        rig.wait(minutes=1)
        rig.wait(minutes=11)
        assert hass.writes == [40, 15]

    def test_is_immediate_once_the_car_has_settled(self, rig, hass):
        """Guard: only the first unplug after a dropout is doubted."""
        report(hass, soc=65, plug="on")
        rig.wait(minutes=1)
        report(hass, plug="off")
        rig.wait(minutes=1)
        assert rig.state() == "idle"

    def test_after_a_restart_while_offline(self, rig, hass, coordinator_cls):
        again = Rig(coordinator_cls, hass, [sensor_car()], desired={"A": 80}).start()
        report(hass, soc=65, plug="off")
        again.wait(seconds=30)
        report(hass, plug="on")
        again.wait(seconds=30)
        again.wait(minutes=11)
        assert hass.writes == [40]

    def test_does_not_turn_the_manual_switch_off(self, coordinator_cls, hass):
        report(hass, soc=40, plug="on")
        rig = Rig(
            coordinator_cls, hass, [sensor_car()], desired={"A": 80}, plugged={"A": True}
        ).start()
        report(hass, plug="unavailable")
        rig.wait(minutes=11)
        report(hass, plug="off")
        rig.wait(seconds=30)
        assert rig.c.get_manual_plugged_in("A")

    def test_a_car_that_was_not_plugged_in_is_not_doubted(self, coordinator_cls, hass):
        """Guard: or every car would read unknown for a while after a restart."""
        report(hass, soc=40, plug="unavailable")
        rig = Rig(coordinator_cls, hass, [sensor_car()]).start()
        report(hass, plug="off")
        assert rig.poll()["vehicle_summaries"][0]["plugged_in"] is False


class TestChargingCarDropsOut:
    """B is charging; A still says it is plugged in from earlier."""

    @pytest.fixture
    def cars(self):
        return [sensor_car("A"), sensor_car("B")]

    @pytest.fixture
    def rig(self, coordinator_cls, hass, cars):
        report(hass, "A", soc=50, plug="on")
        report(hass, "B", soc=50, plug="off")
        rig = Rig(coordinator_cls, hass, cars, desired={"A": 100, "B": 80}).start()
        rig.wait(minutes=11)
        report(hass, "B", plug="on")
        rig.poll()
        rig.wait(minutes=11)
        assert hass.writes == [50, 30]
        report(hass, "B", soc="unavailable", plug="unavailable")
        return rig

    def test_the_other_does_not_take_over(self, rig, hass):
        rig.wait(minutes=1)
        data = rig.wait(hours=2)
        assert data["connected_vehicle"]["name"] == "B"
        report(hass, "B", soc=60, plug="on")
        rig.wait(minutes=1)
        rig.wait(minutes=11)
        assert (hass.writes, rig.state("B")) == ([50, 30], "target_set")

    def test_nor_after_a_restart(self, rig, hass, coordinator_cls, cars):
        rig.poll()
        again = Rig(coordinator_cls, hass, cars, desired={"A": 100, "B": 80}).start()
        again.wait(minutes=1)
        again.wait(minutes=11)
        assert hass.writes == [50, 30]

    def test_nor_if_it_drops_out_too(self, rig, hass):
        report(hass, "A", plug="unavailable")
        rig.wait(minutes=1)
        report(hass, "A", plug="off")
        rig.wait(seconds=30)
        report(hass, "A", plug="on")
        rig.wait(seconds=30)
        rig.wait(minutes=11)
        assert hass.writes == [50, 30]

    def test_one_newly_plugged_in_does(self, rig, hass):
        rig.wait(minutes=1)
        report(hass, "A", plug="off")
        rig.wait(minutes=1)
        report(hass, "A", plug="on")
        rig.wait(minutes=1)
        rig.wait(minutes=11)
        assert hass.writes == [50, 30, 50]
        assert rig.state("B") == "idle"

    @pytest.mark.parametrize("b_plug", ["unavailable", "on"])
    def test_turning_its_switch_on_does(self, rig, hass, b_plug):
        report(hass, "B", plug=b_plug)
        rig.wait(minutes=1)
        rig.c.set_manual_plugged_in("A", True)
        rig.wait(minutes=1)
        rig.wait(minutes=11)
        assert rig.c.get_manual_plugged_in("A")
        assert hass.writes == [50, 30, 50]


class TestCalendar:
    """The clock starts at 18:00 on Thursday 1 January 2026."""

    @pytest.fixture
    def rig(self, plugged_in, hass):
        hass.set(READY_BY, "06:00")
        for day, soc in (("thursday", 50), ("friday", 70), ("saturday", 90)):
            plugged_in.c.set_calendar_soc("A", day, soc)
        plugged_in.c.set_use_calendar("A", True)
        return plugged_in

    def test_evening_plug_in_uses_tomorrow(self, rig, hass):
        data = rig.wait(minutes=11)
        assert hass.writes == [30]
        assert data["vehicle_summaries"][0]["desired_soc_source"] == "friday"

    def test_flat_ignores_the_calendar(self, rig, hass):
        rig.c.set_use_calendar("A", False)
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

    def test_unknown_ready_by_time(self, rig, hass):
        hass.set(READY_BY, "unavailable")
        rig.wait(minutes=11)
        assert hass.writes == [30]


class TestCarLeftPluggedIn:
    """
    Calendar on, car never unplugged, at 40% on Thursday evening.

    Ready by 06:00: Friday 70%, Saturday 90%, every other day 100%.
    """

    @pytest.fixture
    def rig(self, plugged_in, hass):
        hass.set(READY_BY, "06:00")
        plugged_in.c.set_calendar_soc("A", "friday", 70)
        plugged_in.c.set_calendar_soc("A", "saturday", 90)
        plugged_in.c.set_use_calendar("A", True)
        plugged_in.wait(minutes=15)
        assert hass.writes == [30]
        return plugged_in

    def at(self, rig, when):
        _Clock.now = datetime.fromisoformat(when).replace(tzinfo=timezone.utc)
        return rig.poll()

    def test_next_day_is_set_once_after_the_ready_by_time(self, rig, hass):
        hass.set("sensor.A", "70")
        self.at(rig, "2026-01-02T05:59")
        assert rig.state() == "target_set"
        self.at(rig, "2026-01-02T06:00")
        assert rig.state() == "waiting"
        assert hass.writes == [30]
        data = self.at(rig, "2026-01-02T06:10")
        assert hass.writes == [30, 20]
        assert data["vehicle_summaries"][0]["desired_soc_source"] == "saturday"
        self.at(rig, "2026-01-02T23:00")
        self.at(rig, "2026-01-03T05:59")
        assert hass.writes == [30, 20]

    def test_never_during_the_charge(self, rig, hass):
        for hour, soc in enumerate((45, 50, 60, 69)):
            hass.set("sensor.A", str(soc))
            self.at(rig, f"2026-01-02T0{hour}:30")
        assert hass.writes == [30]

    def test_a_sleeping_car_is_left_until_it_reports(self, rig, hass):
        self.at(rig, "2026-01-02T06:00")
        self.at(rig, "2026-01-02T08:00")
        assert hass.writes == [30]
        hass.set("sensor.A", "70")
        self.at(rig, "2026-01-02T09:00")
        self.at(rig, "2026-01-02T09:10")
        assert hass.writes == [30, 20]

    def test_an_unchanged_soc_is_right_if_no_charge_was_needed(self, rig, hass):
        """At 95%: above Saturday's 90%, then below Sunday's 100%."""
        hass.set("sensor.A", "95")
        self.at(rig, "2026-01-02T06:00")
        self.at(rig, "2026-01-02T06:10")
        assert hass.writes == [30, 5]
        self.at(rig, "2026-01-03T06:00")
        self.at(rig, "2026-01-03T06:10")
        assert hass.writes == [30, 5, 5]

    def test_a_later_ready_by_time_moves_the_end_of_the_day(self, rig, hass):
        """Set after the target was: the charge must not be cut into at 06:00."""
        hass.set("sensor.A", "60")
        hass.set(READY_BY, "09:00")
        self.at(rig, "2026-01-02T06:30")
        self.at(rig, "2026-01-02T08:59")
        assert (hass.writes, rig.state()) == ([30], "target_set")
        self.at(rig, "2026-01-02T09:00")
        assert rig.state() == "waiting"

    def test_across_a_restart(self, rig, hass, coordinator_cls):
        hass.set("sensor.A", "70")
        _Clock.now = datetime(2026, 1, 2, 6, 5, tzinfo=timezone.utc)
        again = Rig(coordinator_cls, hass, [sensor_car()]).start()
        assert hass.writes == [30]
        again.c.set_use_calendar("A", True)
        again.c.set_calendar_soc("A", "saturday", 90)
        self.at(again, "2026-01-02T06:06")
        self.at(again, "2026-01-02T06:16")
        assert hass.writes == [30, 20]

    def test_flat_mode_never_updates(self, rig, hass):
        rig.c.set_use_calendar("A", False)
        hass.set("sensor.A", "70")
        self.at(rig, "2026-01-02T06:00")
        self.at(rig, "2026-01-05T12:00")
        assert (hass.writes, rig.state()) == ([30], "target_set")

    def test_a_car_without_a_soc_sensor_never_updates(self, coordinator_cls, hass):
        rig = Rig(coordinator_cls, hass, [manual_car()], manual={"A": 40}).start()
        rig.c.set_use_calendar("A", True)
        rig.wait(minutes=11)
        rig.wait(days=3)
        rig.wait(minutes=11)
        assert hass.writes == [60]

    def test_upgrade_with_a_target_already_set(self, rig, hass):
        """A session saved by an earlier version says nothing of its day."""
        del rig.c._vehicle_states["A"]["ready_day"], rig.c._vehicle_states["A"]["written_soc"]
        hass.set("sensor.A", "50")
        self.at(rig, "2026-01-01T22:00")
        assert (hass.writes, rig.state()) == ([30], "target_set")
        hass.set("sensor.A", "70")
        self.at(rig, "2026-01-02T06:00")
        assert rig.state() == "waiting"

    def test_the_readme_example(self, coordinator_cls, hass):
        """README, "When the target changes". 5 January 2026 is a Monday."""
        hass.set(READY_BY, "06:00")
        hass.set("sensor.A", "40")
        hass.set("binary_sensor.A", "off")
        _Clock.now = datetime(2026, 1, 5, 17, 0, tzinfo=timezone.utc)
        rig = Rig(coordinator_cls, hass, [sensor_car()]).start()
        rig.c.set_use_calendar("A", True)
        rig.c.set_calendar_soc("A", "tuesday", 70)
        rig.c.set_calendar_soc("A", "wednesday", 90)

        hass.set("binary_sensor.A", "on")
        self.at(rig, "2026-01-05T18:00")
        self.at(rig, "2026-01-05T18:10")
        assert hass.writes == [30]
        hass.set("sensor.A", "70")
        self.at(rig, "2026-01-06T06:00")
        self.at(rig, "2026-01-06T06:10")
        assert hass.writes == [30, 20]
        hass.set("binary_sensor.A", "off")
        hass.set("sensor.A", "50")
        self.at(rig, "2026-01-06T08:00")
        self.at(rig, "2026-01-06T17:59")
        assert hass.writes == [30, 20]
        hass.set("binary_sensor.A", "on")
        self.at(rig, "2026-01-06T18:00")
        self.at(rig, "2026-01-06T18:10")
        assert hass.writes == [30, 20, 40]

    def test_a_lone_car_with_no_plug_sensor(self, coordinator_cls, hass):
        """Always counts as plugged in, so the ready-by time is what sets its target."""
        hass.set(READY_BY, "06:00")
        hass.set("sensor.A", "40")
        rig = Rig(coordinator_cls, hass, [sensor_car(plug=False)], desired={"A": 80}).start()
        rig.c.set_use_calendar("A", True)
        rig.wait(minutes=11)
        hass.set("sensor.A", "70")
        self.at(rig, "2026-01-02T06:00")
        self.at(rig, "2026-01-02T06:10")
        assert hass.writes == [60, 30]


class TestConnectedCar:
    """What the charger's sensors read, whichever car is plugged in."""

    @pytest.fixture
    def rig(self, coordinator_cls, hass):
        for name, soc in (("A", "40"), ("B", "50")):
            hass.set(f"sensor.{name}", soc)
            hass.set(f"binary_sensor.{name}", "off")
        return Rig(
            coordinator_cls, hass, [sensor_car("A"), sensor_car("B")],
            desired={"A": 80, "B": 70},
        ).start()

    def read(self, data):
        car = data["connected_vehicle"]
        return (car and car["name"], data["target_percent"], data["target_set"])

    def test_from_plug_in_to_unplug(self, rig, hass):
        assert self.read(rig.data) == (None, None, False)
        hass.set("binary_sensor.B", "on")
        assert self.read(rig.poll()) == ("B", None, False)
        assert self.read(rig.wait(minutes=11)) == ("B", 20, True)
        hass.set("sensor.B", "60")
        assert rig.poll()["connected_vehicle"]["current_soc"] == 60
        hass.set("binary_sensor.B", "off")
        assert self.read(rig.poll()) == (None, None, False)

    @pytest.mark.parametrize("dry_run", [False, True])
    def test_the_target_is_held_while_charging(self, rig, hass, dry_run):
        """An automation may copy it; the would-be target falls as the SoC rises."""
        rig.c._config["dry_run"] = dry_run
        hass.set("binary_sensor.B", "on")
        rig.poll()
        rig.wait(minutes=11)
        would_be = []
        for soc in (52, 58, 64, 70):
            hass.set("sensor.B", str(soc))
            data = rig.wait(hours=1)
            assert self.read(data) == ("B", 20, True)
            would_be.append(data["connected_vehicle"]["would_be_target"])
        assert would_be == [18, 12, 6, 5]
        assert hass.writes == ([] if dry_run else [20])

    def test_another_car_takes_over(self, rig, hass):
        hass.set("binary_sensor.B", "on")
        rig.poll()
        rig.wait(minutes=11)
        hass.set("binary_sensor.A", "on")
        assert self.read(rig.poll()) == ("A", None, False)

    def test_a_dropout_is_not_a_disconnection(self, rig, hass):
        hass.set("binary_sensor.B", "on")
        rig.poll()
        rig.wait(minutes=11)
        hass.set("binary_sensor.B", "unavailable")
        assert self.read(rig.poll()) == ("B", 20, True)

    def test_a_car_always_unavailable_is_not_connected(self, rig, hass):
        hass.set("binary_sensor.A", "unavailable")
        assert self.read(rig.poll()) == (None, None, False)

    def test_connected_but_not_set_while_a_write_fails(self, rig, hass):
        hass.error = Exception("no")
        hass.set("binary_sensor.B", "on")
        rig.poll()
        assert self.read(rig.wait(minutes=11)) == ("B", None, False)

    def test_recalculate_keeps_the_old_target_until_the_new_one(self, rig, hass):
        hass.set("binary_sensor.B", "on")
        rig.poll()
        rig.wait(minutes=11)
        hass.set("sensor.B", "40")
        rig.c.request_recalculate("B")
        assert self.read(rig.poll()) == ("B", 20, False)
        assert self.read(rig.wait(minutes=11)) == ("B", 30, True)

    def test_the_target_survives_a_restart(self, rig, hass, coordinator_cls):
        hass.set("binary_sensor.B", "on")
        rig.poll()
        rig.wait(minutes=11)
        again = Rig(
            coordinator_cls, hass, [sensor_car("A"), sensor_car("B")],
            desired={"A": 80, "B": 70},
        ).start()
        assert self.read(again.data) == ("B", 20, True)

    def test_it_is_what_was_written(self, rig, hass):
        """Raised by an older Octopus Energy integration's minimum."""
        hass.set(TARGET, "80", min=10)
        hass.set("sensor.B", "69")
        hass.set("binary_sensor.B", "on")
        rig.poll()
        assert self.read(rig.wait(minutes=11)) == ("B", 10, True)
