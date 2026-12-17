"""
Unit tests for octopus_evse_iog_manager calculations.

These are pure unit tests — no Home Assistant install required. See conftest.py
for why the module is loaded by path rather than imported as a package.
"""
from datetime import datetime

import pytest

from conftest import calculations

calculate_charging_time = calculations.calculate_charging_time
calculate_iog_target_percent = calculations.calculate_iog_target_percent
calculate_required_energy = calculations.calculate_required_energy
select_active_vehicle = calculations.select_active_vehicle


class TestCalculateRequiredEnergy:
    def test_full_charge_no_losses(self):
        result = calculate_required_energy(100, 0, 100, 0)
        assert result["net_kwh"] == 100.0
        assert result["gross_kwh"] == 100.0

    def test_full_charge_10pct_losses(self):
        result = calculate_required_energy(100, 0, 100, 10)
        assert result["net_kwh"] == 100.0
        assert abs(result["gross_kwh"] - 111.111) < 0.01

    def test_already_at_target(self):
        result = calculate_required_energy(77, 80, 80, 10)
        assert result["net_kwh"] == 0.0

    def test_partial_charge(self):
        result = calculate_required_energy(60, 50, 80, 10)
        assert result["net_kwh"] == 18.0
        assert abs(result["gross_kwh"] - 20.0) < 0.01


class TestCalculateIOGTargetPercent:
    """
    Formula under test (matches the proven reference Jinja template):
        kwh_needed  = (desired% - current%) / 100 × vehicle_battery_kwh
        iog_target% = kwh_needed / registered_battery_kwh × 100
    Rounded up to an int, clamped to [5, 100].
    """

    def test_same_vehicle_as_registered_full_charge(self):
        # Ariya is both the plugged-in vehicle and the registered vehicle
        target = calculate_iog_target_percent(
            current_soc_percent=0,
            desired_soc_percent=100,
            vehicle_battery_kwh=87,
            registered_battery_kwh=87,
        )
        assert target == 100

    def test_ariya_65_to_100_registered_87(self):
        # Confirmed real-world scenario: 65% -> 100%, 87kWh battery == registered
        target = calculate_iog_target_percent(
            current_soc_percent=65,
            desired_soc_percent=100,
            vehicle_battery_kwh=87,
            registered_battery_kwh=87,
        )
        assert target == 35

    def test_smaller_vehicle_scaled_down(self):
        # Corsa (50kWh) plugged in, registered vehicle is Ariya (87kWh)
        # kwh_needed = 40% of 50 = 20 kWh
        # target = 20 / 87 * 100 = 22.99 -> 23
        target = calculate_iog_target_percent(
            current_soc_percent=40,
            desired_soc_percent=80,
            vehicle_battery_kwh=50,
            registered_battery_kwh=87,
        )
        assert target == 23

    @pytest.mark.parametrize(
        ("current", "desired", "battery", "registered", "expected"),
        [
            (40, 80, 64, 85, 31),      # 30.12
            (39.5, 80, 50, 50, 41),    # 40.5, from a SoC sensor with decimals
            (93, 100, 64, 85, 6),      # 5.27, just over the least accepted
            (0.5, 100, 85, 85, 100),   # 99.5
        ],
    )
    def test_a_fraction_is_rounded_up(self, current, desired, battery, registered, expected):
        assert calculate_iog_target_percent(current, desired, battery, registered) == expected

    @pytest.mark.parametrize("battery", [50, 58.1, 63.7, 77.4, 87])
    def test_a_whole_number_stays_as_it_is(self, battery):
        """Float error must add or lose nothing: 0.55 x 100 is 55.00000000000001."""
        for delta in range(5, 101):
            assert calculate_iog_target_percent(100 - delta, 100, battery, battery) == delta

    def test_larger_vehicle_scaled_up(self):
        # Plugged-in vehicle bigger than registered — target can exceed
        # what current_soc alone would suggest, clamped at 100
        target = calculate_iog_target_percent(
            current_soc_percent=0,
            desired_soc_percent=50,
            vehicle_battery_kwh=100,
            registered_battery_kwh=50,
        )
        # kwh_needed = 50 kWh, target = 50/50*100 = 100
        assert target == 100

    def test_already_at_desired_soc(self):
        target = calculate_iog_target_percent(
            current_soc_percent=80,
            desired_soc_percent=80,
            vehicle_battery_kwh=60,
            registered_battery_kwh=87,
        )
        assert target == 5  # clamped to minimum

    def test_clamped_to_minimum_5(self):
        target = calculate_iog_target_percent(
            current_soc_percent=99,
            desired_soc_percent=100,
            vehicle_battery_kwh=10,
            registered_battery_kwh=200,
        )
        assert target == 5

    def test_clamped_to_maximum_100(self):
        target = calculate_iog_target_percent(
            current_soc_percent=0,
            desired_soc_percent=100,
            vehicle_battery_kwh=200,
            registered_battery_kwh=10,
        )
        assert target == 100


class TestSelectActiveVehicle:
    def _make_vehicle(self, name, soc, plugged, battery=60, desired=100):
        return {
            "name": name,
            "battery_kwh": battery,
            "current_soc": soc,
            "plugged_in": plugged,
            "desired_soc": desired,
            "charging_loss": 10,
        }

    def test_no_vehicles(self):
        assert select_active_vehicle([]) is None

    def test_none_plugged_in(self):
        vehicles = [self._make_vehicle("A", 50, False), self._make_vehicle("B", 30, False)]
        assert select_active_vehicle(vehicles) is None

    def test_single_plugged_in(self):
        vehicles = [self._make_vehicle("A", 50, True), self._make_vehicle("B", 30, False)]
        result = select_active_vehicle(vehicles)
        assert result["name"] == "A"

    def test_multiple_plugged_picks_largest_deficit(self):
        vehicles = [self._make_vehicle("A", 80, True), self._make_vehicle("B", 20, True)]
        result = select_active_vehicle(vehicles)
        assert result["name"] == "B"

    def test_unavailable_soc_excluded(self):
        vehicles = [self._make_vehicle("A", None, True), self._make_vehicle("B", 40, True)]
        result = select_active_vehicle(vehicles)
        assert result["name"] == "B"


class TestChargingTime:
    """Two-phase charging time with rate-limit knee and losses."""

    def test_corsa_taper_80_to_100(self):
        r = calculate_charging_time(50, 80, 100, 7, 10, 95, 2.9)
        assert abs(r["phase1_hours"] - 1.19) < 0.02
        assert abs(r["phase2_hours"] - 0.958) < 0.02
        assert abs(r["total_hours"] - 2.148) < 0.02

    def test_no_taper_default_knee_100(self):
        r = calculate_charging_time(50, 20, 100, 7, 10, 100, 0)
        assert r["phase2_hours"] == 0.0
        assert abs(r["total_hours"] - 6.349) < 0.02

    def test_desired_below_knee_phase1_only(self):
        r = calculate_charging_time(50, 20, 80, 7, 10, 95, 2.9)
        assert r["phase2_hours"] == 0.0
        assert abs(r["phase1_hours"] - 4.762) < 0.02

    def test_current_above_knee_phase2_only(self):
        r = calculate_charging_time(50, 97, 100, 7, 10, 95, 2.9)
        assert r["phase1_hours"] == 0.0
        assert abs(r["phase2_hours"] - 0.575) < 0.02

    def test_already_full_zero(self):
        r = calculate_charging_time(50, 100, 100, 7, 10, 95, 2.9)
        assert r["total_hours"] == 0.0

    def test_desired_below_current_zero(self):
        r = calculate_charging_time(50, 90, 50, 7, 10, 95, 2.9)
        assert r["total_hours"] == 0.0

    def test_losses_lengthen_time(self):
        no_loss = calculate_charging_time(50, 0, 100, 7, 0, 100, 0)
        with_loss = calculate_charging_time(50, 0, 100, 7, 10, 100, 0)
        assert with_loss["total_hours"] > no_loss["total_hours"]


class TestWriteRetryDelay:
    def test_doubles_up_to_thirty_minutes(self):
        delays = [calculations.write_retry_delay_seconds(n) for n in range(1, 8)]
        assert delays == [60, 120, 240, 480, 960, 1800, 1800]

    def test_a_long_outage_stays_at_the_cap(self):
        assert calculations.write_retry_delay_seconds(100_000) == 1800


class TestNextReadyDay:
    """5 January 2026 is a Monday."""

    @pytest.mark.parametrize(
        ("now", "ready_by", "day"),
        [
            ("2026-01-05T18:00", "06:00", "tuesday"),
            ("2026-01-06T02:00", "06:00", "tuesday"),
            ("2026-01-06T05:59", "06:00", "tuesday"),
            ("2026-01-06T06:00", "06:00", "wednesday"),
            ("2026-01-06T09:00", "11:00:00", "tuesday"),
            ("2026-01-04T22:00", "06:00", "monday"),
            ("2026-01-06T09:00", "unavailable", "tuesday"),
            ("2026-01-06T18:00", None, "wednesday"),
        ],
    )
    def test_day(self, now, ready_by, day):
        ready = calculations.parse_ready_by(ready_by)
        date = calculations.next_ready_day(datetime.fromisoformat(now), ready)
        assert calculations.WEEKDAYS[date.weekday()] == day


class TestReadyByNames:
    def test_read_as_expected_once_spaces_are_collapsed(self):
        names = [" ".join(calculations.ready_by_name(d).split()) for d in calculations.WEEKDAYS]
        assert names[0] == "Ready by Monday"
        assert names[-1] == "Ready by Sunday"

    def test_sort_into_weekday_order(self):
        names = [calculations.ready_by_name(d) for d in calculations.WEEKDAYS]
        assert sorted(names) == names
