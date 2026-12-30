# WaterH smart bottle for Home Assistant

Local Bluetooth integration for WaterH bottles (Vita / Boost). It works through any
Home Assistant Bluetooth adapter or an **ESPHome Bluetooth proxy with `active: true`**.
The protocol was reverse engineered from the waterH Android app 3.5.1. See
`custom_components/waterh/protocol.py`.

Tested on a WaterH Boost 32oz, firmware 1.1.3. Vita support follows the app's code but
hasn't been tried on hardware.

> This is an unofficial community project. It is not affiliated with, endorsed by or
> supported by WaterH. "WaterH" and the WaterH logo are trademarks of their owner and are
> used here only to identify the bottles this integration works with.

## Install

1. Copy `custom_components/waterh` into your HA config's `custom_components/` folder.
2. Restart Home Assistant.
3. Wake the bottle (pick it up or tap it) and **close the waterH phone app**. The bottle
   accepts only one connection at a time.
4. The bottle should be auto-discovered. If it isn't, go to Settings → Devices → Add
   integration → *WaterH Smart Bottle*.

ESPHome proxy minimum config:

```yaml
esp32_ble_tracker:
  scan_parameters:
    active: true
bluetooth_proxy:
  active: true
```

## How it works

HA never holds the connection open. Every poll interval (30 min by default), and
whenever the bottle advertises (it wakes when you pick it up or drink), HA connects,
reads the state and the drink log, then disconnects. The phone app keeps
working, as long as it isn't connected at that moment.

Once the drink log is saved in HA, HA tells the bottle to delete it, the same as the phone
app does after a sync. See [Using the phone app too](#using-the-phone-app-too). Nothing
else on the bottle is changed unless you use a control (goal, light, name, buttons) or
turn on one of the write options below.

## Entities: where each value comes from

Some values are reported by the bottle; others are worked out by Home Assistant
because the bottle has no such value. Use this table to know what to expect.

| Entity | Source | What to expect |
| --- | --- | --- |
| Battery, Charging, Firmware, Bottle clock | Bottle | Exactly what it reports at each contact. Bottle clock is disabled by default. |
| Water temperature, TDS, Water level | Bottle, Vita (001) only | The Boost doesn't report these. Water level uses the app's formula. |
| Daily goal (number) | Bottle (read and write) | Follows the bottle, so a goal set in the phone app shows up in HA too. |
| Intake today | Drink log | The sum of today's logged drinks. Can be lower than the bottle's display if some drinks never reached HA, for example on the day you add the bottle or when the phone app took them. |
| Goal progress | Calculated | Intake today ÷ goal, shown with one decimal (change it in the entity's settings). The bottle's display drops the decimals, so 9.9% here is 9% there. Can go above 100%. |
| Drinks today, Last drink, Last drink time | Drink log | Every sip the bottle logged, with its own time and amount, no matter how many there were between two contacts. |
| Total intake | Drink log | Since you added the integration, not the app's lifetime figure. Its long-term history is the imported intake statistic, see [Drink log and history](#drink-log-and-history). |
| Last contact | HA | When HA last reached the bottle. |
| Reminder mode, Reminder interval (select), Reminders start / end (time) | Bottle (read and write) | The bottle's hydration reminder. Changes made in the app show up in HA. See [Hydration reminders](#hydration-reminders). |
| Reminder light mode / color (select) | Set only | The bottle never reports these, so HA shows what it last sent. A change made in the app won't show up. |
| Bottle name (text), Show name on display (switch) | Set only | Same as the app's rename and "Show bottle name in display": on uploads the name as a rendered image, off clears it. The bottle can't report what it shows, so HA shows what it last sent. |
| Refresh, Flash light, Sync clock, Recalibrate (buttons) | Commands | See [Buttons](#buttons). |
| Firmware (update) | Bottle + WaterH's server | Installed version from the bottle, latest from WaterH's release list. Check only: see [Firmware updates](#firmware-updates). |

Each new drink fires a `waterh_drink` event with `amount` (mL), `timestamp`,
`temperature`, `tds` and `source` (always `log`).

### Live values while the bottle sleeps

The bottle is asleep most of the time. Live sensors keep their last known value
(also after an HA restart) instead of going unavailable. Check **Last contact** to see
how fresh they are.

### Units

The bottle always measures in millilitres. The waterH app converts to oz on the phone,
and no unit setting is ever sent over Bluetooth.

* Volume sensors report mL and Home Assistant converts them to your unit system
  (fl. oz. on US customary). You can change the unit per entity in its settings.
* The daily goal follows the **Volume unit** option (Automatic follows your HA unit
  system). In fl. oz. it uses the app's conversion: 29.574 mL per fl oz, with the goal
  rounded to 10 mL. So 110 fl oz in HA is the same goal as the app's "110 oz".

### Buttons

* **Refresh**: connect now instead of waiting for the next poll.
* **Flash light**: makes the bottle light flash (to find it).
* **Sync clock**: sends the same goal + time + reminder message the app sends on every
  connection, repeating the bottle's current goal and reminder schedule so only the
  clock changes.
* **Recalibrate**: the app's recalibration. Stand the bottle upright on a flat surface
  first. Waits up to 30 s for the bottle to report success or failure.

### Hydration reminders

The same settings as the app's hydration reminder screen, stored on the bottle:

* **Reminder mode**
  * *Smart*: glow if you haven't drunk during the interval.
  * *Periodic*: glow every interval, whether or not you drank.
  * *Off*: no glow.
* **Reminder interval**: 15, 30, 45, 60, 90 or 120 minutes, the app's choices. If the
  bottle holds a value the app doesn't offer, it shows as unknown until you pick one.
* **Reminders start / end**: reminders only happen between these times.

The app's "periodic" with "glow bottle" unticked is the same as *Off* for the bottle: any
other reminders it gives come from the phone, not the bottle. The glow uses the reminder
light mode and color.

### Bottle name on the display

The name scrolls across the display once and then disappears. The phone app gives the
same result, so this appears to be how the firmware shows it. The app renders the name
in a newer wrapped layout when the bottle reports firmware 1.1.6 or later (newer bottle
models; the Boost 32oz's current public release is 1.1.3), and HA follows the same rule.

### Firmware updates

The Firmware update entity compares the bottle's version with the release WaterH publishes
for its model, the same list the phone app checks (`https://api.waterh.com/config/ble/`).
HA fetches it once a day with a plain anonymous request; no account or bottle details are
sent. Releases are matched on the bottle's Bluetooth name (for example `WaterH-Boost-32oz`).
If WaterH lists nothing for your model, the latest version shows as unknown.

Installing isn't supported: use the phone app. The bottle uses a standard Telink OTA, so
flashing through a proxy is technically possible, but it can't be tested until WaterH
publishes a new release, and a failed flash could leave the bottle unusable. Release
notes on the server are a single line ("new version 1.1.3 for boost 32oz"), so there's
no real changelog. Version numbers differ by model: a 1.1.5 for the 946 mL Boost isn't
an update for the 32oz.

## Options

* **Poll interval**: minutes between scheduled contacts (default 30).
* **Keep the bottle clock in sync**: off by default. When on, HA runs Sync clock if the
  bottle's clock is more than 60 s off.
* **Volume unit**: Automatic (HA unit system), mL or US fl. oz. See [Units](#units).
* **Send today's intake to the bottle display**: off by default. Overwrites the bottle's
  daily counter with HA's figure.
* **Keep drink logs on the bottle (advanced)**: off by default. See below.

### Using the phone app too

The bottle has one drink log, and whoever reads it clears it: the phone app does, and so
does HA. Drinks that HA picked up first won't show in the app, and the other way round.

If the app should still see the drinks HA read, turn on **Keep drink logs on the bottle**.
The bottle only hands over its 48 oldest drinks at a time, so HA then gets no newer ones
until the app has synced. HA shows a repair notice when that happens.

## Drink log and history

The bottle logs every drink with its time and amount. HA copies those records into its own
drink log, and all the intake sensors are calculated from it. Each record has a source:

| Source | Meaning |
| --- | --- |
| `log` | A drink exactly as the bottle logged it. All new records are this. |
| `counter`, `catchup` | Estimates written by versions 0.4.0 and 0.4.1, where one record can cover several sips. No longer created, and removed when the real log records arrive. |
| `migrated` | Per-day totals carried over from version 0.3 (one record per day). |

**Storage.** The log lives in `config/.storage/waterh.<bottle address>` (the current
year) plus one file per finished year, `waterh.<bottle address>.<year>`, which is never
rewritten. Nothing is ever trimmed. The files are part of HA backups. They're named after
the bottle, so **removing and re-adding the bottle keeps its history**.

**Statistics.** The log is also imported into a long-term statistic,
`waterh:<bottle address>_intake` (mL, running sum), placing each drink in the hour you
actually drank it, even when HA reads the log hours later. Chart it with the
statistics-graph card, for example daily totals for the last month:

```yaml
type: statistics-graph
entities:
  - waterh:aabbccddeeff_intake
stat_types: [change]
period: day
days_to_show: 30
chart_type: bar
```

Upgrading from 0.3: the Total intake sensor no longer records its own statistics, so HA may
show a repair asking to delete its old statistics. That's safe to accept.

**Actions.**

* `waterh.get_drinks` returns the records for a time range (default: today), with totals.
  Useful in scripts and for the dashboard card.
* `waterh.clear_history` permanently deletes the bottle's drink log, its yearly files and
  its imported statistic. Use it when you want to start over; removing the bottle doesn't
  do this.

```yaml
action: waterh.get_drinks
data:
  config_entry_id: <your bottle's entry>
  start: "2026-12-18 00:00:00"
response_variable: log
```

## Location tracking (Bermuda)

[Bermuda BLE Trilateration](https://github.com/agittins/bermuda) can track which room the
bottle is in, alongside this integration, with no changes on either side. Bermuda only
listens to advertisements, so the two don't interfere. Expect the location to update
only while the bottle is awake and advertising; when it sleeps, Bermuda will show it as
away/unknown after its timeout. Room-level accuracy needs proxies in several rooms.

## Known limitations

* One connection at a time: if the phone app is connected, HA can't reach the bottle
  until it disconnects (and the other way round).
* The bottle keeps logging while HA can't reach it and HA catches up later. How many drinks
  it can hold isn't known.
* Reminder light, bottle name and show-name can't be read from the bottle.
* Not yet confirmed on hardware: the standalone clock sync and recalibration replies,
  and anything on a Vita bottle.

## Debugging

```yaml
logger:
  logs:
    custom_components.waterh: debug
```

Every message sent (`->`) and received (`<-`) is logged as hex, plus the Bluetooth
packet size (MTU) on each connection. Please include these lines when reporting a
mismatch.

## Development

```bash
pip install pytest-homeassistant-custom-component
pytest
```

The tests include frames captured from a real Boost bottle.

## Credits and licences

- This integration: [MIT](LICENSE).
- Display text is rendered with [Inter](https://github.com/rsms/inter) (Regular 3.19),
  Copyright 2016-2020 The Inter Project Authors, bundled under the
  [SIL Open Font License 1.1](custom_components/waterh/fonts/OFL.txt). It's the font the
  phone app uses, so the bottle shows the same lettering.
- [Pillow](https://python-pillow.org/) (HPND licence) ships with Home Assistant itself;
  it isn't bundled here.
- The Bluetooth protocol was worked out by studying the behaviour of the waterH Android app
  so this integration can interoperate with bottles you own. No WaterH code or firmware is
  included in this repository.
- The brand icon is WaterH's logo, used only to identify the product (see the notice at
  the top).
