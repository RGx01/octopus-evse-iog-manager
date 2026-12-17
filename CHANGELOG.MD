# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.5.0] - Unreleased

### Added
- **A location sensor for each vehicle (optional).** A car plugged in away from home
  took over from the one charging at home, whose session was dropped, and its own
  target was written to the home charger. With a location sensor a car counts as
  plugged in only at home. `home` is home, unknown is waited for, and anything else is
  away. Set it in **Configure → Edit an existing vehicle**. **Session State** shows how it is
  being read, in its `location` attribute.
- **Manual Plugged In now works for a car with a plug sensor**, for one that is asleep
  and hasn't reported being plugged in. It overrides the car's plug and location
  sensors, and turns itself off when the car is unplugged, leaves, or another vehicle
  is plugged in.

- **A 7-day desired SoC calendar.** Each vehicle has a new **Calendar SoC** switch. Off, the
  one flat Desired SoC is used, as before. On, there is one for each day of the week, all
  100% to start with. The day used is the one the car will be ready on, from Octopus's
  ready-by time, not the one it is plugged in on. A car left plugged in is given the next
  day's target after each ready-by time, if it has a SoC sensor that has changed since.
- **A Charger device, describing whichever car is plugged in**, so automations needn't know
  your cars by name: EV Connected, Connected EV, EV SoC, EV Desired SoC, Charge Target,
  Charge Target Set, Would-be Charge Target, EV Energy Required, EV Estimated Charging Time
  and Wait Timer. The README shows how to set the charge target from your own automation.
- **A Desired SoC In Use sensor** for each car, with the flat value or the calendar's, so automations and
  dashboards have one thing to read whichever is on.
- The README describes what happens when a car goes offline, and what can't be protected against.
- The README warns that after smart charge is switched off with the car plugged in, the
  car must be disconnected for at least a minute.

### Fixed
- **A failed write is now retried.** The session was marked `target_set` before the
  write, so if Octopus refused it the target was never set and the car looked done.
  A vehicle now reaches `target_set` only once the write succeeds. Until then it is
  retried after 1, 2, 4, 8 and 16 minutes, then every 30, while the vehicle stays
  plugged in. This covers Octopus's internal error `KT-CT-4374`, a timeout, and the
  charge target entity being missing or unavailable. **IOG Manager Status** shows
  `write_retrying` meanwhile.
- **A vehicle without a SoC sensor could be given a stale target.** Plugging in
  without pressing Recalculate wrote a target worked out earlier, often from the 50%
  and 100% defaults. The target is now always worked out at the moment it is written.
- **Recalculate wrote nothing after a dry run** when the target came out the same,
  because the dry run had been recorded as a real write. Recalculate now always
  writes, including when the target has since been changed in the Octopus app.
- **A restart or config change during the wait could write a target for 100%**,
  before your Desired SoC had been restored. Nothing is written until it has.
- **A restart reset the session of a vehicle using the Manual Plugged In switch**, so
  its target was written again. 1.4.1 fixed this only for vehicles with a plug sensor.
- **An earlier car could take over from the latest one** after a restart, or after its
  plug sensor dropped out and came back, when both reported being plugged in.
- **A car coming back online could have its target rewritten part-way through a charge**, if it
  said it was unplugged before it said it was plugged in. An unplug that follows a dropout now
  counts only once it has lasted for the stabilisation delay.
- **Another car could take over when the charging car went offline**, if it still said it was
  plugged in from earlier. Now it has to be plugged in later than the charging car.
- **Manual Plugged In turned itself straight off** if another vehicle's sensor said that one had
  been plugged in more recently. Turning it on now counts as the latest plug-in.

### Changed
- **IOG Calculated Charge Target is now Charge Target, on the Charger device**, with the same
  entity ID. It survives a restart, its attributes follow the car's SoC, and it is no longer
  cleared when another car is unplugged. IOG Manager Status moves there too.
- **A SoC sensor that is unavailable no longer blocks the write.** The last SoC it gave
  is used, and is remembered across a restart. A car asleep at home hasn't used any.
- **Recalculate is available for every vehicle.** It was disabled where a plug sensor
  drives the write, leaving no way to have the target worked out again.
- **Manual Plugged In turns off when another vehicle is plugged in**, including one
  detected by its plug sensor. Before, only another switch did that.
- **The charge target is rounded up to a whole number**, not down, so the car is never asked for
  less than it needs: 30.2% is now sent as 31%, not 30%.
- **The lowest charge target is now 5%**, down from 10%, as Octopus now accepts it.
  Octopus Energy integrations from before August 2026 still refuse less than 10%; with
  one of those, 10% is written.

### Internal
- Tests now cover the coordinator's state machine and its writes, with Home Assistant
  stubbed so the suite still needs only pytest.
- Pushing a tag now publishes it: `vX.Y.Z-bN` as a pre-release, `vX.Y.Z` as a release.

## [1.4.4] - 2026-07-17

Two bugs reported by [@reedy](https://github.com/reedy), both introduced by
earlier 1.4.x releases and both only visible once someone else installed it.

### Fixed
- **The Recalculate button failed to be created for every user**
  ([#17](https://github.com/RGx01/octopus-evse-iog-manager/issues/17)).
  `button.py` referenced `CONF_VEHICLE_PLUG_SENSOR` without importing it, raising
  `NameError: name 'CONF_VEHICLE_PLUG_SENSOR' is not defined` and taking the whole
  button platform down with it. Introduced in 1.4.0 alongside the always-plugged
  single-vehicle rule.
- **"Energy Required" logged an error on every startup**
  ([#16](https://github.com/RGx01/octopus-evse-iog-manager/issues/16)).
  The sensor declared `device_class: energy` together with `state_class:
  measurement`, which Home Assistant rejects — the energy device class is meant
  for meters that accumulate, so it only accepts `None`, `total` or
  `total_increasing`. The state class has been removed: this is a forward-looking
  estimate that rises and falls as the SoC and target change, so it never
  accumulates and `total_increasing` would be untrue. The sensor keeps its kWh
  unit and energy formatting and behaves exactly as before; it is simply no longer
  offered to long-term statistics, which it was never eligible for anyway.
- Removed unused imports in `coordinator.py` and `sensor.py`.

### Internal
- **Added a lint job to CI.** Issue #17 was an undefined name — a bug a linter
  catches instantly, in any file, without a Home Assistant install. The unit tests
  couldn't see it because they don't import the HA-facing modules. `ruff check`
  now runs on every pull request across the whole codebase with Pyflakes'
  correctness rules (undefined names, unused imports, syntax errors) and no style
  rules.
- Added static checks on every sensor's `device_class` / `state_class` pairing, so
  an incompatible combination fails CI rather than surfacing as a runtime error in
  users' logs.

### Notes
- `select_active_vehicle()` in `calculations.py` is no longer used by the
  coordinator — `_enforce_single_plugged_in()` replaced it — but is still exported
  and unit tested. It is left in place for now; the tests covering it do not
  reflect live behaviour.

## [1.4.3] - 2026-07-17

### Fixed
- **1.4.2 failed to set up.** Two coordinator attributes (`_vehicle_calc` and
  `_manual_calc_requested`) were accidentally moved out of `__init__` when the
  session-persistence code was added in 1.4.1, so they were never initialised and
  the first update raised
  `AttributeError: 'OctopusIOGCoordinator' object has no attribute '_manual_calc_requested'`.
  If you are on 1.4.0, upgrade straight to 1.4.3 and skip 1.4.1 and 1.4.2.

### Internal
- **Added static wiring tests.** The existing unit tests only cover
  `calculations.py` — roughly 11% of the component — which is why the 1.4.2 and
  1.4.3 setup failures both shipped green. Both were valid Python that only broke
  when Home Assistant instantiated the coordinator, so they were invisible to
  tests that never import it. Five new AST-based checks close that gap without
  needing a Home Assistant install:
  - every `self._*` attribute read by the coordinator is initialised in `__init__`
  - no attribute is introduced outside `__init__`
  - the `OctopusIOGCoordinator(...)` call site matches the constructor signature
  - `async_load_session_state()` runs before `async_config_entry_first_refresh()`
  - `async_unload_entry` flushes the pending session save

  Both shipped bugs were reproduced and confirmed to turn these red.

## [1.4.2] - 2026-07-17

### Fixed
- **1.4.1 failed to set up.** That release shipped the updated `coordinator.py`
  alongside the previous `__init__.py`, which didn't pass the new `entry_id`
  argument, so setup raised
  `TypeError: OctopusIOGCoordinator.__init__() missing 1 required positional argument: 'entry_id'`
  and the integration never loaded. No functional change beyond pairing the two
  files correctly — if you are on 1.4.0, upgrade straight to 1.4.2 and skip 1.4.1.

## [1.4.1] - 2026-07-17

Reliability release: the charge target is no longer re-written after it has been
set. Restarts, upgrades, config reloads and sensor dropouts previously all caused
a spurious re-write, sometimes from stale or fabricated data.

### Fixed
- **A restart, upgrade or config reload no longer re-writes the charge target.**
  Session state was held in memory only, so any of these started again from IDLE
  and wrote the target a second time for a car that was already sorted. Per-vehicle
  session state (state, plug-detected time, last written target) is now persisted
  and restored on setup.
- **A plug sensor dropout is no longer mistaken for an unplug.** Plug state is now
  tri-state: `True`, `False`, or **unknown** when the sensor is `unavailable`,
  `unknown`, missing or unrecognised. Unknown holds the current state instead of
  resetting the session, so a blip no longer causes a re-write on recovery.
- **The charge target is never written from a fabricated SoC.** When a vehicle has
  a SoC sensor that is currently unavailable, its SoC now resolves to *unknown*
  rather than silently falling back to the manual value (which defaulted to 50%).
  Previously a dropout during the stabilisation window could write a target
  computed from that 50% — e.g. a car at 80% wanting 100% would have written 57%
  instead of 20%, scheduling roughly triple the energy. The existing
  "SoC unavailable — staying WAITING" guard could never fire; it now does.
- `last_written_target` is tracked **per vehicle** rather than as a single shared
  value.

### Internal
- **A test suite now runs on every pull request.** 56 unit tests covering the
  charging-time model, target/energy calculations, active-vehicle selection and
  the new tri-state plug resolution, alongside the existing hassfest and HACS
  checks. The tests are deliberately free of Home Assistant imports, so they need
  no pinned HA install and the suite runs in well under a second.
- `resolve_plug_state()` moved from `coordinator.py` into the pure
  `calculations.py` module so it can be unit tested without Home Assistant.

### Notes
- Upgrading to 1.4.1 starts with no saved session state, so a car that is already
  plugged in gets one final re-write on the first run. Subsequent restarts won't.
- If you unplug, drive and re-plug entirely while Home Assistant is down, the
  restored session still reads TARGET_SET and the target will be stale — press
  **Recalculate** to refresh it.

## [1.4.0] - 2026-07-16

### Fixed
- **Removing a SoC or plug sensor from a vehicle now actually works.** The
  optional sensor fields used a voluptuous `default`, which meant clearing one
  in the UI simply omitted it from the submitted data and the old value was put
  straight back — so a sensor could never be removed, and the vehicle's entities
  kept behaving as though it were still configured. They now use a suggested
  value instead, so clearing a field genuinely drops it and the vehicle's
  entities update on the next reload.

### Changed
- **"Manual SoC" renamed to "EV SoC at Plug in"** — clearer about what the value
  is actually for. The entity ID is unchanged, so existing dashboards and
  automations keep working; only the display name differs.
- **Controls that can't do anything are now disabled (hidden) rather than shown.**
  Following the existing behaviour of "Manual Plugged In" when a plug sensor is
  configured, entities made redundant by your configuration are now disabled in
  the entity registry, and re-enable automatically if your configuration changes
  to make them relevant again. Specifically:
  - **"EV SoC at Plug in"** is disabled for vehicles that have a SoC sensor —
    the sensor always wins, so manual entry had no effect.
  - **"Manual Plugged In"** is disabled when only one vehicle is configured.
    With a single vehicle there is nothing to disambiguate, so it is treated as
    always plugged in and **Recalculate becomes the trigger** for writing the
    charge target. Add a second vehicle and the switch returns.
  - **"Recalculate"** is disabled only where a plug event already drives the
    write — i.e. vehicles with a SoC sensor *and* an automatic plug trigger. It
    stays available for vehicles with no SoC sensor, and for a lone
    always-plugged vehicle (where no plug event can ever occur).

  If you have explicitly enabled or disabled one of these entities yourself,
  your choice is respected and left alone.

## [1.3.2] - 2026-07-16

### Fixed
- **Desired SoC and Manual SoC now step in 1% increments** instead of 5%, so you
  can set an exact target rather than being snapped to the nearest five.

## [1.3.1] - 2026-07-05

### Changed
- **Estimated Charging Time now displays as `Hh Mm Ss`** (e.g. "2h 8m 53s")
  instead of a decimal number of minutes. Numeric values (`total_seconds`,
  `total_minutes`, `total_hours`) remain available in the sensor's attributes
  for automations and graphs.

## [1.3.0] - 2026-07-05

> **Upgrading?** Max charger power is now a **per-vehicle** setting (it was global
> in 1.2.0). After updating, go to **Configure → Edit an existing vehicle** and set
> each vehicle's charge rate. Existing vehicles fall back to your old global value
> (or 7 kW) until re-saved.

### Changed
- **Max charger power moved from a global setting to per-vehicle.** Different cars
  charge at different rates, so the charge rate — and therefore the estimated
  charging time — is now set per vehicle. Existing configs fall back to the
  previous global value until each vehicle is re-saved.

### Fixed
- Removed a stale global charging-loss field left over from the 1.2.0 move to
  per-vehicle losses.

## [1.2.0] - 2026-07-02

> **Upgrading from 1.1.x?** The new per-vehicle options (charging loss, rate-limit
> SoC and power) won't appear on your existing vehicles automatically. After
> updating, go to **Settings → Devices & Services → Octopus EVSE IOG Manager →
> Configure → Edit an existing vehicle** and save each vehicle once to pick up the
> new fields. Until then, each vehicle uses sensible defaults (10% loss, no taper).

### Added
- **Estimated Charging Time sensor** (per vehicle) — estimates wall-clock time
  to reach the desired SoC using a two-phase model: full charger power up to the
  vehicle's rate-limit knee, then the reduced rate above it, with charging losses
  factored in. Reported in minutes, with hours and per-phase detail in attributes.
- **Per-vehicle rate-limit modelling** — each vehicle can specify the SoC at which
  it tapers (e.g. 95%) and the reduced power it limits to (e.g. 2.9 kW). A knee of
  100% (the default) means no taper and the power field is ignored.
- **Typical Max Charger Power** global setting (default 7 kW) — the charge rate
  below the knee.

### Changed
- **Charging loss is now per-vehicle** rather than a single global value, so each
  car can have its own efficiency. Existing configs fall back to the old global
  value until re-saved.

## [1.1.1] - 2026-07-01

### Fixed
- **Octopus charge target entity is now auto-discovered** by pattern
  (`number.octopus_energy_*_intelligent_charge_target`) instead of a fixed name.
  The real entity contains an account-specific segment, so the previous
  hardcoded name did not match on most setups and live mode would silently write
  nothing. Warns if more than one match is found (multiple accounts).

## [1.1.0] - 2026-07-01

First public release.

### Features
- **Automatic Intelligent Charge Target** scaled to the registered battery size,
  so the target is correct for whichever EV is plugged in:
  `iog_target% = (desired − current) / 100 × vehicle_kWh / registered_kWh × 100`.
- **Per-vehicle devices**, each with its own entities: desired SoC, manual SoC,
  manual plugged-in switch, recalculate button, and sensors for SoC, session
  state, wait timer, energy required, and the would-be charge target.
- **Would-be Charge Target sensor** showing the exact % that would be written to
  Octopus — updated live for sensor-SoC vehicles, on button press for manual-SoC.
- **Sensor or manual SoC**, and **sensor or manual plug detection** — both
  optional per vehicle.
- **One-vehicle-at-a-time enforcement**: manual plug switches behave as radio
  buttons; simultaneous sensor plug-ins resolve to the most-recently-plugged.
- **Stabilisation delay** after plug-in before reading SoC (configurable), for
  slow car integrations.
- **Dry run mode** — calculate and display everything without writing to Octopus.
- **Calculation decoupled from plug state**: informational sensors update
  continuously (or on demand for manual SoC), even when nothing is plugged in.
  The actual write to Octopus only happens when a vehicle is plugged in, the
  stabilisation delay has elapsed, and dry run is off.
- **Local brand images** (`brand/`) — the pink tentacle + Type 2 connector icon
  appears automatically on Home Assistant 2026.3+.

### Requirements
- Home Assistant 2026.3 or newer.
- The Octopus Energy integration on an active Intelligent Go tariff.

[1.5.0]: https://github.com/RGx01/octopus-evse-iog-manager/releases/tag/v1.5.0
[1.4.4]: https://github.com/RGx01/octopus-evse-iog-manager/releases/tag/v1.4.4
[1.4.3]: https://github.com/RGx01/octopus-evse-iog-manager/releases/tag/v1.4.3
[1.4.2]: https://github.com/RGx01/octopus-evse-iog-manager/releases/tag/v1.4.2
[1.4.1]: https://github.com/RGx01/octopus-evse-iog-manager/releases/tag/v1.4.1
[1.4.0]: https://github.com/RGx01/octopus-evse-iog-manager/releases/tag/v1.4.0
[1.3.2]: https://github.com/RGx01/octopus-evse-iog-manager/releases/tag/v1.3.2
[1.3.1]: https://github.com/RGx01/octopus-evse-iog-manager/releases/tag/v1.3.1
[1.3.0]: https://github.com/RGx01/octopus-evse-iog-manager/releases/tag/v1.3.0
[1.2.0]: https://github.com/RGx01/octopus-evse-iog-manager/releases/tag/v1.2.0
[1.1.1]: https://github.com/RGx01/octopus-evse-iog-manager/releases/tag/v1.1.1
[1.1.0]: https://github.com/RGx01/octopus-evse-iog-manager/releases/tag/v1.1.0