# Octopus EVSE IOG Manager

<img src="https://raw.githubusercontent.com/RGx01/octopus-evse-iog-manager/main/custom_components/octopus_evse_iog_manager/brand/icon.png" align="right" width="120" alt="Octopus EVSE IOG Manager logo">

A Home Assistant custom integration that **automatically sets the correct Intelligent Charge Target** on Octopus Energy's Intelligent Go (IOG) tariff — so whichever EV is plugged into your charger reaches your desired state of charge by the ready time, without manual fiddling.

Works with the [BottlecapDave Octopus Energy integration](https://github.com/BottlecapDave/HomeAssistant-OctopusEnergy), writing to its Intelligent Charge Target entity.

[![Validate](https://github.com/RGx01/octopus-evse-iog-manager/actions/workflows/validate.yml/badge.svg)](https://github.com/RGx01/octopus-evse-iog-manager/actions/workflows/validate.yml)

---

## What it does

Intelligent Go expresses its charge target as a percentage of the **registered** battery size (the EV registered with your EVSE when you signed up). If you have more than one EV, or a car whose battery differs from the registered one, the target percentage has to be scaled so the *energy delivered* is right.

This integration handles that scaling automatically:

```
kwh_needed  = (desired_SoC% − current_SoC%) / 100 × plugged_in_vehicle_kWh
iog_target% = kwh_needed / registered_battery_kWh × 100
```

Octopus only takes a whole number, so a fraction is rounded **up**: 30.2% is sent as 31%.
That way the car is never asked for less than it needs.

It also estimates the gross grid energy (including charging losses) and the total charging time, so you can see how much will be drawn and how long it will take — separate from what ends up in the battery.

> [!WARNING]
> **If smart charge is switched off while the car stays plugged in, the charger has to be
> reset by hand.** Disconnect the car, **wait at least 1 minute**, then reconnect it.
> Otherwise charging doesn't behave as it should. This applies however smart charge was
> switched off: in the Octopus app, or from Home Assistant.

## Key features

- **Per-vehicle management** — each EV is its own device with its own entities and its own settings.
- **Automatic scaling** — target is correct regardless of which EV is plugged in.
- **Sensor or manual SoC** — use your car integration's SoC sensor, or enter it by hand via **EV SoC at Plug in**. Where a sensor is configured it always wins, so the manual entry is disabled for that vehicle.
- **Sensor or manual plug detection** — use a plug/charger sensor, or a manual "plugged in" switch.
- **One-at-a-time enforcement** — only one vehicle can be plugged in; manual switches behave like radio buttons, sensor conflicts resolve to most-recently-plugged. With a single vehicle configured there is nothing to disambiguate, so it is treated as always plugged in and the manual switch is hidden.
- **Estimated charging time** — per-vehicle two-phase estimate that accounts for the vehicle's charge rate, its end-of-charge taper, and charging losses.
- **Stabilisation delay** — waits (configurable) after plug-in before reading SoC, for slow car integrations.
- **Flat or 7-day desired SoC** — one desired SoC for every charge, or a different one for each day of the week.
- **Set once per session** — writes the target once, then leaves it alone until unplugged or you press recalculate. With the 7-day calendar, a car left plugged in gets one each day.
- **Protected from dropouts** — a car that goes offline while charging, or comes back with wrong readings, doesn't get its target rewritten. See [When a car goes offline](#when-a-car-goes-offline).
- **Dry run mode** — calculate and display everything without writing to Octopus, to validate first.
- **Would-be target sensor** — always shows what *would* be written, updated live for sensor-SoC vehicles.

## How charging time is estimated

Each vehicle's **Estimated Charging Time** uses a two-phase model:

1. **Full power** from the current SoC up to the vehicle's rate-limit knee, at its max charger power.
2. **Reduced power** from the knee up to the desired SoC (many EVs taper near full).

Charging losses inflate the grid energy, lengthening the estimate. If a vehicle's rate-limit SoC is left at **100%** (the default), no taper is modelled and the reduced-power value is ignored.

Example — a 50 kWh car, 7 kW charger, 10% loss, tapering to 2.9 kW at 95%, charging 80% → 100%:
- 80 → 95% at 7 kW ≈ 71 min
- 95 → 100% at 2.9 kW ≈ 57 min
- **Total ≈ 2 h 8 m** (that slow final 5% is why modelling the knee matters)

## Requirements

- Home Assistant **2026.3** or newer.
- [Octopus Energy integration](https://github.com/BottlecapDave/HomeAssistant-OctopusEnergy) installed and on an active Intelligent Go tariff.
- **A single EVSE configured in the Octopus Energy integration** — see [Limitations](#limitations).
- Optionally, a per-vehicle SoC sensor and/or plug sensor (both can be manual instead).

## Installation

### Via HACS (custom repository)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=RGx01&repository=octopus-evse-iog-manager&category=integration)

1. HACS → three-dot menu → **Custom repositories**
2. Add `https://github.com/RGx01/octopus-evse-iog-manager` with category **Integration**
3. Install **Octopus EVSE IOG Manager**
4. Restart Home Assistant
5. **Settings → Devices & Services → Add Integration → Octopus EVSE IOG Manager**

### Trying a beta

Betas are pre-releases, which HACS doesn't offer unless you ask:

1. **Settings → Devices & Services → HACS**, and open this integration's device.
2. Enable its **Pre-release** entity, which is disabled by default, and turn it on.
3. Install the update HACS then offers, and restart Home Assistant.

A beta replaces the version you have and keeps your settings. Turn on **Dry run** if you
would rather it didn't write to Octopus. You are offered the release once it is out.

To go back, turn **Pre-release** off, choose **Redownload** on the integration's page in
HACS, pick the version you want, and restart.

### Manual

Copy `custom_components/octopus_evse_iog_manager/` into your HA `config/custom_components/` directory and restart.

## Configuration

### Global settings
- **Registered EV battery size (kWh)** — the battery Octopus has on record; the reference for scaling.
- **Plug-in stabilisation delay (minutes)** — how long to wait after plug-in before reading SoC.
- **Dry run** — calculate and display only, don't write to Octopus.

### Per vehicle
- **Name** and **usable battery capacity (kWh)**.
- **Max charger power (kW)** — the vehicle's typical charge rate (default 7 kW). Used for charging-time estimates.
- **Charging loss (%)** — round-trip loss for this vehicle (default 10%).
- **Rate-limit SoC (%)** — the SoC where the car tapers (e.g. 95%). Leave at 100% for no taper.
- **Rate-limited power (kW)** — the reduced rate above the knee (used only if the knee is below 100%).
- **SoC sensor** and **plug sensor** — both optional. Leave the SoC sensor blank to enter the vehicle's SoC by hand via its **EV SoC at Plug in** number; leave the plug sensor blank to use its [Manual Plugged In switch](#the-manual-plugged-in-switch).

- **Location sensor** — optional, for a car that also charges away from home. `home`
  is home, `unknown`/`unavailable` is unknown, and **anything else** (`not_home`,
  `away`, a zone, a town) is away. Don't use a sensor that shows an address: it would
  always read as away. The car's **Session State** sensor shows how it is being read,
  in its `location` attribute.

### Reconfiguring / after an upgrade

To change settings or pick up new options added in an update, go to **Settings → Devices & Services → Octopus EVSE IOG Manager → Configure**, choose **Edit an existing vehicle**, and save. New per-vehicle fields default to sensible values until you set them.

## Entities (per vehicle)

Entities your configuration makes redundant are **disabled** automatically, and
re-enable themselves if the configuration changes to make them relevant again.
If you enable or disable one of them yourself, that choice is respected.

| Entity | Purpose |
|---|---|
| `number.…_desired_soc` | Target charge level you want, when **Calendar SoC** is off |
| `switch.…_calendar_soc` | On to use a target charge level for each day instead. See [The 7-day calendar](#the-7-day-calendar) |
| `number.…_ready_by_monday` … `_sunday` | Target charge level for each day, when **Calendar SoC** is on |
| `number.…_manual_soc` | **EV SoC at Plug in** — the SoC to use for vehicles with no SoC sensor (disabled if a sensor is configured) |
| `switch.…_manual_plugged_in` | Says the vehicle is plugged in at home, whatever its sensors say (disabled for a lone vehicle with no plug sensor). See [The Manual Plugged In switch](#the-manual-plugged-in-switch) |
| `button.…_recalculate` | Recalculate and (if applicable) write the target |
| `sensor.…_would_be_charge_target` | The % that would be written to Octopus |
| `sensor.…_estimated_charging_time` | Estimated time to reach the desired SoC |
| `sensor.…_soc` | Effective SoC in use |
| `sensor.…_desired_soc_in_use` | The desired SoC in use, flat or from the calendar. For [automations and dashboards](#using-the-desired-soc-in-automations) |
| `sensor.…_energy_required` | Estimated gross grid energy |
| `sensor.…_session_state` | idle / waiting / target_set |
| `sensor.…_wait_timer` | Countdown during stabilisation delay |

## Sensors for whichever car is connected

The **Charger** device describes the car that is plugged in, whichever it is, so an
automation or dashboard needn't know your cars by name.

| Entity | Shows |
|---|---|
| `binary_sensor.iog_charger_ev_connected` | On when a car is plugged in at home |
| `sensor.iog_charger_connected_ev` | Its name, or `None` |
| `sensor.iog_charger_ev_soc` | Its SoC |
| `sensor.iog_charger_ev_desired_soc` | Its desired SoC, flat or from the [calendar](#the-7-day-calendar) |
| `sensor.iog_calculated_charge_target` | **Charge Target**: the charge to add last written to Octopus for it. Doesn't change during a charge |
| `sensor.iog_charger_would_be_charge_target` | What would be written now. **Falls as the car charges** |
| `binary_sensor.iog_charger_charge_target_set` | On once its target has been written |
| `sensor.iog_charger_wait_timer` | What is left of the stabilisation delay, in seconds |
| `sensor.iog_charger_ev_energy_required` | The grid energy it still needs |
| `sensor.iog_charger_ev_estimated_charging_time` | How long that should take |
| `sensor.iog_manager_status` | What the integration is doing |

**Connected and set are different.** **EV Connected** is about the cable. **Charge Target
Set** is about the target, and is off while one is being worked out: for the stabilisation
delay after a plug-in, a **Recalculate**, or a ready-by time with the calendar on, and for as
long as Octopus refuses a write. Meanwhile **Charge Target** still shows the one before. To
act when everything is settled, wait for **Charge Target Set** (`from: "off"` stops a restart of
Home Assistant from counting):

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.iog_charger_charge_target_set
    from: "off"
    to: "on"
actions:
  - action: notify.notify
    data:
      message: >-
        {{ states('sensor.iog_charger_connected_ev') }} is at
        {{ states('sensor.iog_charger_ev_soc') }}% and will charge to
        {{ states('sensor.iog_charger_ev_desired_soc') }}%
```

With no car connected, everything about the car is `unknown`. A lone vehicle with no plug
sensor always counts as connected. In dry run, **Charge Target Set** still comes on, though
nothing is written: its `dry_run` attribute says so.

### Charge Target or Would-be Charge Target?

| | Charge Target | Would-be Charge Target |
|---|---|---|
| Shows | What was last written to Octopus, or in dry run would have been | What would be written now |
| While the car charges | **Stays the same** | **Falls**, as the car needs less |
| Changes | Only when a new target is due: for a new plug-in, a **Recalculate**, or the next day of the calendar | Whenever the SoC or desired SoC does |
| During the stabilisation delay | The one before, or `unknown` after a plug-in | The one about to be set |
| Use it for | Automations that set or depend on the target | Seeing what would happen |

The charger's **Would-be Charge Target** is the connected car's own. For a car without a SoC
sensor it changes only when you press **Recalculate** or a target is written.

### Setting the charge target yourself

To have your own automation set the charge target, turn on dry run and copy **Charge
Target**.

> [!WARNING]
> Don't copy a **Would-be Charge Target**, the charger's or a car's. Your automation would
> go on lowering the target as the car charges.

```yaml
triggers:
  - trigger: state
    entity_id: sensor.iog_calculated_charge_target
    not_to:
      - unknown
      - unavailable
conditions:
  - condition: template
    value_template: >-
      {{ states('sensor.iog_calculated_charge_target') | float(0)
         != states('number.octopus_energy_YOUR_DEVICE_intelligent_charge_target') | float(0) }}
actions:
  - action: number.set_value
    target:
      entity_id: number.octopus_energy_YOUR_DEVICE_intelligent_charge_target
    data:
      value: "{{ states('sensor.iog_calculated_charge_target') }}"
```

Keep both safeguards. Without `not_to`, Home Assistant also runs the automation each time one
of the sensor's attributes changes, and those follow the car's SoC. The condition stops it
writing the same target again after a restart. Unlike the integration, this doesn't try
again if Octopus refuses the write.

## Limitations

**One EVSE only.** This integration supports a single EVSE (charger) configured in
the Octopus Energy integration. It discovers the Intelligent Charge Target entity by
matching `number.octopus_energy_*_intelligent_charge_target`, and expects exactly one
match. If you have more than one Octopus account or EVSE set up, several entities will
match, the integration will use the first one it finds and log a warning — which may
not be the charger you intended.

Multiple *vehicles* on that one EVSE are fully supported — that is the whole point of
the integration. It is multiple *chargers* that aren't.

## When does it write to Octopus?

The Intelligent Charge Target is written on **one transition only** — a vehicle
reaching `TARGET_SET` — which requires all of:

- the vehicle is plugged in (a lone vehicle with no plug sensor always counts as
  plugged in),
- the stabilisation delay has elapsed (skipped when you press Recalculate for a
  vehicle without a SoC sensor),
- there is a **real** SoC reading, if only an earlier one,
- if it has a location sensor, the vehicle is at home (turning on **Manual Plugged In**
  counts as both plugged in and at home),
- dry run is off.

If the write fails, the vehicle stays in `WAITING` and it is tried again after 1
minute, then 2, 4, 8 and 16, then every 30 minutes until it works or the vehicle is
unplugged. **IOG Manager Status** shows `write_retrying` meanwhile, and each failure
is logged. Octopus's "An internal error occurred" (`KT-CT-4374`) is one such failure.

The lowest target Octopus accepts is 5%, so that is what is written for a vehicle
already at its desired SoC.

Once set, the target is left alone for the rest of that charging session. The exception is
a car left plugged in with the [7-day calendar](#when-the-target-changes) on, which is given a
new target each day.

A car going offline, or a restart of Home Assistant, doesn't cause another write: see
[When a car goes offline](#when-a-car-goes-offline).

To force a fresh write at any time, press **Recalculate**. It writes even when the
target works out the same as last time. It doesn't write for a vehicle that is away,
or whose location is unknown, unless its **Manual Plugged In** switch is on.

The target isn't corrected if the car later reports a different SoC. If your car is slow
to report after a drive, raise the stabilisation delay, or press **Recalculate** once it has.

The would-be target, energy and charging-time sensors update regardless of all
this, so you can always see what it *would* do — pressing Recalculate updates
them even with nothing plugged in.

## When a car goes offline

Car integrations drop out, and cars sleep. Either can happen while a car is plugged in or
charging, so the charge target is protected from it. In short: **offline is never taken as
unplugged, and a target that has been set isn't set again because the car went offline or
came back.**

"Offline" here means that the car's sensors are `unavailable`, `unknown` or missing.

### After the target is set

| What happens | What it does |
|---|---|
| The car goes offline while charging, and comes back | Nothing. The session is held, for however long it takes. |
| It comes back saying it is unplugged, then corrects itself | Nothing. An unplug that follows a dropout counts only once it has lasted for the **stabilisation delay**. At any other time an unplug counts at once. |
| Its SoC drops out, or comes back wrong (0%, say) | Nothing. The target isn't worked out again during a charge. |
| Its location drops out, or drifts away from home | Nothing. Only an unplug ends the session. |
| It goes offline while another car still says it is plugged in from earlier | Nothing. Another car takes over only if it is plugged in later. |
| Home Assistant restarts, or the integration is updated or reconfigured | Nothing. The session is saved, and carries on even if the car is offline at the time. |

### Before the target is set

This is during the stabilisation delay, or while a refused write is being tried again.

| What is offline | What it does |
|---|---|
| Only the SoC | The last SoC it gave is used. A car asleep at home hasn't used any. If it has never given one, nothing is written until it does: a default is never used. |
| The plug sensor, or the location sensor | Nothing is written until it is back. If the delay is over by then, the target is written straight away. |
| Octopus, or the Octopus Energy integration | The write is [tried again](#when-does-it-write-to-octopus) until it works. |

### More than one car

| What happens | What it does |
|---|---|
| A car is plugged in away from home | With a location sensor, it counts as not plugged in, so it can't displace the one charging at home. Without one, it takes over. |
| Two cars both say they are plugged in at home | The one plugged in most recently is used. |
| The charging car is offline, and another is plugged in | The other car takes over, as only one can be on the charger. |

### What it can't protect against

- **A wrong SoC at the moment the target is written** is believed, if it is a number. Press
  **Recalculate** once the car shows the right one.
- **Unplugging, driving and plugging in again, all while the car is offline**, looks like one
  long session, so no new target is set. The same goes for a replug within the stabilisation
  delay of the car coming back. Press **Recalculate**.
- **A dropout of under 30 seconds** can fall between two checks and go unseen. A false unplug
  straight after one counts at once.
- **The daily target of the [7-day calendar](#a-car-left-plugged-in)** uses the last SoC the car
  gave, which may be from part-way through its charge if only the SoC is still offline. If the
  plug sensor is offline too, it waits.

## The 7-day calendar

Each vehicle has a **Calendar SoC** switch:

- **Off** (the default): **Desired SoC** is used for every charge.
- **On**: the desired SoC is that of the day the car will be ready, from **Ready by Monday** to
  **Ready by Sunday**. The week repeats until you change it, and every day starts at 100%.

**The day is the one the charge is for, not the one you plug in on.** It is the day of
Octopus's next ready-by time. Plugged in on Monday evening to be ready at 06:00, the car
charges to Tuesday's SoC; so does one plugged in at 02:00 on Tuesday. If the ready-by time
can't be read, a charge started before noon is for that day and a later one for the next.

If the car already has more than the day's SoC, the least Octopus accepts is written (5%).

The **Desired SoC In Use** sensor shows the SoC being used, and its `source` attribute the
day it is from.

### When the target changes

With the calendar on, the target is set, after the stabilisation delay:

- **when the car is plugged in**, for the day it will next be ready; and
- **when the ready-by time passes with the car still plugged in**, for the following day.

For example, with a ready-by time of 06:00 and a 10-minute delay:

| When | What happens |
|---|---|
| Monday 18:00, plugged in | At 18:10 the target is set for **Tuesday** |
| Tuesday 06:00, still plugged in | At 06:10 the target is set for **Wednesday** |
| Tuesday 08:00, unplugged | Nothing is set while the car is away |
| Tuesday 18:00, plugged in again | At 18:10 the target for **Wednesday** is worked out again, from the car's new SoC |

Had the car been unplugged before 06:00 on Tuesday, nothing would have been set until it was
plugged in again.

A target is never rewritten during its charge, and changing the calendar doesn't alter one
already written: press **Recalculate** for that.

With the calendar off, the target is set only when the car is plugged in, or when you press
**Recalculate**.

### A car left plugged in

The next day's target needs an up-to-date SoC, or it would ask for the same charge again:

- **With a SoC sensor**, if the last target asked for a charge, it waits until the reading
  has changed since. A car asleep, still showing the SoC from before its charge, is left
  alone until it reports, and its target is then set after the delay.
- **Without a SoC sensor**, there is no daily target, as **EV SoC at Plug in** is out of
  date after the first charge. Enter the new SoC and press **Recalculate**.

A lone vehicle with no plug sensor always counts as plugged in, so plugging it in isn't
noticed. With a SoC sensor and the calendar on, its target is set after each ready-by time;
otherwise only **Recalculate** sets a new one.

### Using the desired SoC in automations

For the car that is plugged in, whichever it is, read the charger's **EV Desired SoC**: see
[Sensors for whichever car is connected](#sensors-for-whichever-car-is-connected).

For one particular car, plugged in or not, read its **Desired SoC In Use**
(`sensor.…_desired_soc_in_use`). It is right in either mode:

| Calendar SoC | It shows | `source` |
|---|---|---|
| Off | **Desired SoC** | `flat` |
| On | The **Ready by** value of the day the car will next be ready | `monday` … `sunday` |

It follows a change within 30 seconds. With the calendar on it moves to the next day as soon
as the ready-by time passes, so until a new target is written it is ahead of the one in
Octopus: for the stabilisation delay, or longer for a car that is asleep or unplugged.

It can only be read. To change the SoC from an automation, set **Desired SoC**, or with the
calendar on that day's **Ready by** value. Turning the calendar on leaves **Desired SoC** as
it was, to go back to.

### A different ready-by time for some days

The ready-by time is Octopus's, and is set through the Octopus Energy integration. This
automation makes it 09:00 at weekends and 06:00 on weekdays, setting it at noon the day
before. Use your own entity in place of the one shown. Not every charger has one: Ohme
doesn't.

```yaml
alias: Ready-by time for tomorrow
triggers:
  - trigger: time
    at: "12:00:00"
actions:
  - action: select.select_option
    target:
      entity_id: select.octopus_energy_YOUR_DEVICE_intelligent_target_time
    data:
      option: "{{ '09:00' if now().isoweekday() in (5, 6) else '06:00' }}"
```

The calendar follows it. Octopus holds one time for each day of the week, and the Octopus
Energy integration sets all seven to the same.

## The Manual Plugged In switch

Turning it on says "this vehicle is plugged in at home", and that is believed over the
vehicle's own sensors. It doesn't touch the charger or start a charge.

**When to use it**

- The vehicle has no plug sensor.
- The vehicle is asleep. One left parked for days may sleep to save its 12 V battery, and
  not report being plugged in. Its last known SoC is still right, as it hasn't moved.

A vehicle whose plug sensor works doesn't need it. With only one vehicle and no plug sensor
the switch is disabled, as that vehicle always counts as plugged in. It can be turned on by
hand or from an automation (a charger's own sensor, an NFC tag).

**When it is turned on**

1. The vehicle counts as plugged in at home, whatever its plug and location sensors say.
2. Any other vehicle stops counting as plugged in, even if its sensors still say it is, and
   its switch turns off.
3. The vehicle goes to `waiting` for the stabilisation delay.
4. The target is worked out and, unless dry run is on, written to Octopus once. It uses the
   SoC sensor or the last value that gave. With no SoC sensor it uses **EV SoC at Plug in**,
   so set that first.
5. The vehicle goes to `target_set`. If it was there already, nothing is written again.

**It turns itself off when**

- the vehicle's plug sensor goes from plugged in to unplugged (straight after a
  [dropout](#when-a-car-goes-offline), only once that has lasted for the stabilisation delay),
- its location goes from home to away, or
- another vehicle is plugged in at home.

A sensor has to agree with the switch first, so one that says "unplugged" all along, because
the vehicle is asleep, doesn't turn it off.

**Otherwise it stays on until you turn it off**, even after a restart. A vehicle with no
plug or location sensor can't end it, so turn it off when you unplug. Left on, the next
plug-in isn't seen as a new session and no new target is written.

When it goes off the vehicle's own sensors count again, and unless they say it is plugged
in the session ends. The target already set in Octopus stays as it is.

## Logo

The pink tentacle-with-a-Type-2-plug icon ships inside the integration at
`custom_components/octopus_evse_iog_manager/brand/` and is picked up
automatically by Home Assistant (2026.3+), appearing on the device page. The
`kraken.svg` source sits alongside the PNGs if you want to re-render or tweak it.

## Development

Unit tests cover the calculation and resolution logic and the coordinator's state
machine, and need no Home Assistant install:

```bash
pip install -r requirements-test.txt
pytest
```

They run automatically on every pull request, alongside hassfest and HACS
validation.

### Releasing

Pushing a tag publishes it, once the tests pass and `manifest.json` carries the same
version. The notes are the version's section of `CHANGELOG.MD`.

- **Beta:** on the feature branch, set the version to `X.Y.Z-bN`, commit, and push the
  tag `vX.Y.Z-bN`. It is published as a pre-release. Leave `main` alone, so that it
  stays at what users have.
- **Release:** set the version to `X.Y.Z`, date its changelog section, merge to `main`,
  and tag that commit `vX.Y.Z`.

## License

MIT — see [LICENSE](LICENSE).

## Disclaimer

Not affiliated with or endorsed by Octopus Energy. Use at your own risk; always verify behaviour in dry run mode before relying on automated charge target changes.
