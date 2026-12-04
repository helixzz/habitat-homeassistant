# Habitat Smart Home – Home Assistant Integration

![Project](https://img.shields.io/badge/project-habitat-blue)
![HA Version](https://img.shields.io/badge/Home%20Assistant-2024.1%2B-green)
![Python](https://img.shields.io/badge/Python-3.10%2B-yellow)

[简体中文](./README.md) | English

## Supported features

| Device type | Features | Status |
|------------|----------|--------|
| CCT Light | On/off, brightness, color temperature | ✅ |
| Smart switch | On/off (multi‑key / scene / 5‑in‑1 panel buttons hidden by default) | ✅ |
| Motorized curtain | Open/close/stop, position | ✅ |
| Motorized curtain · direction | Normal/reversed (`curtainDir`, not exposed in the App — see below) | ✅ |
| 5‑in‑1 environment sensor | Temperature, humidity, PM2.5, PM10, CO2, AQI | ✅ |
| 5‑in‑1 panel · AC | Climate entity: current/target temperature, AC fan (off / 1–6 / auto) | ✅ |
| 5‑in‑1 panel · Humidifier | Humidifier entity: current/target humidity (Fresh Air humidification) | ✅ |
| 5‑in‑1 panel · Fresh Air | Main panel only: Fan entity (Fresh Air supply 0–6 / auto) | ✅ |
| 5‑in‑1 panel · Floor heating | Main panel only: floor heating state, filter/humidifier service hours (read‑only) | ✅ |
| AC (water unit indoor) | Current temperature, set temperature (read‑only sensors) | ✅ |
| Fresh Air unit | Humidity, filter service hours | ✅ |
| Gas alarm | Gas state, concentration | ✅ |

The 5‑in‑1 panel acts as AC, Fresh Air (main panel controls whole‑house supply), and floor heating controller. Target temperature, humidity, and fan speeds are exposed as native **Climate**, **Humidifier**, and **Fan** entities. Optional Number entities are hidden by default in the entity registry; you can enable them under **Settings → Entities**.

**Multiple gateways** are supported: you can add primary and child gateways in the integration options; devices use the API of their assigned gateway.

## Installation

### Option 1: Manual installation

Copy the following from this repository into your Home Assistant config directory under `custom_components/habitat/` (create the `habitat` folder if it does not exist).

**Required files:**

- `__init__.py`, `config_flow.py`, `manifest.json`, `const.py`, `api.py`
- `helpers.py`
- `light.py`, `switch.py`, `cover.py`, `sensor.py`
- `number.py`, `climate.py`, `humidifier.py`, `fan.py`, `select.py`
- `services.yaml` (UI descriptions for the `reapply_curtain_direction` service)
- The `translations/` directory (including `en.json` for English entity names)

**Optional:**

- `brand/` directory: for integration logo in HA (requires HA 2026.3+). See `brand/README.md`.

Example (replace `config` with your HA config path):

```bash
mkdir -p config/custom_components/habitat
cp __init__.py config_flow.py manifest.json const.py api.py helpers.py \
   light.py switch.py cover.py sensor.py number.py climate.py humidifier.py fan.py select.py \
   services.yaml \
   config/custom_components/habitat/
cp -r translations config/custom_components/habitat/
cp -r brand config/custom_components/habitat/ 2>/dev/null || true
```

Then restart Home Assistant.

### Option 2: HACS custom repository (recommended)

This integration is **not in the HACS default store**, but the repository already follows the HACS requirements (`hacs.json` + `brand/icon.png`), so it can be added as a **custom repository** and then updated with one click:

1. Open **HACS** → **⋮** (top right) → **Custom repositories**
2. Repository: `https://github.com/helixzz/habitat-homeassistant`
3. Category: **Integration** → **Add**
4. Back in HACS, search for “栖息地” → open it → **Download** and pick a version (e.g. `v0.3.0`)
5. **Restart Home Assistant**

HACS will notify you about new releases afterwards.

> Note: HACS downloads the whole repository into `custom_components/habitat/` (so `tools/`, `assets/` and the docs come along too). Harmless, just a few extra files in the folder.

### Upgrading

The integration is loaded by Home Assistant, so **a restart (or a reload of the integration) is required** after upgrading:

- **HACS install**: HACS → Habitat → **Update** → restart HA.
- **Manual install**: overwrite the files under `custom_components/habitat/` → restart HA.

> ⚠️ **`services.yaml`** was added in v0.2.1 and **`hacs.json`** in v0.3.0 — don't forget them when upgrading manually (`hacs.json` is only needed by HACS).

## Configuration

### First-time setup

1. Open Home Assistant
2. Go to **Settings** → **Devices & services**
3. Click **Add integration**
4. Search for **栖息地智能家庭** (Habitat Smart Home)
5. Enter:

| Field | Description | Example |
|-------|-------------|--------|
| Gateway IP | Local IP of the Habitat gateway | `192.168.1.100` |
| Gateway UID | Gateway serial / UID | `2G01_00000001` |
| API Key | Authentication key | (see below) |
| Password | Authentication password | (see below) |

After setup, you can add child gateways in the integration **Options** (multiple gateways).

### Getting API credentials

Use your browser’s developer tools (F12) to capture the login request when accessing the Zigbee gateway’s web interface over HTTP. Use the parameters from that request:

```json
{
  "uid": "2G01_00000001",
  "key": "90ff179ea717b44e91ab3100000000006f42f0000000000ae0000000000a812a",
  "pwd": "FDCE1234567890123456710000000000"
}
```

## Devices and entities

The integration discovers and creates:

- **Lights**: ceiling lights, strips, etc.
- **Switches**: smart switches, scene panels, 5‑in‑1 panel keys (switch entities for scene/5‑in‑1 panels are hidden by default; you can unhide them in the entity registry)
- **Covers**: motorized curtains (each curtain device also gets a **direction** select entity, see below)
- **Sensors**: 5‑in‑1 environment (temp, humidity, PM2.5/PM10, CO2, AQI), AC temperature, Fresh Air filter hours, gas alarm
- **5‑in‑1 panel**: each panel has a **Climate** (AC) and **Humidifier** (humidity target) entity; the **main panel** also has a **Fan** (Fresh Air supply) and floor heating state plus filter/humidifier service hour sensors. The main panel is detected automatically (filter or humidifier service hours non‑zero).

## Curtain direction: fixing a curtain installed the wrong way

A curtain motor's direction (normal/reversed) is stored **inside the motor**. Neither the Habitat App nor the hardware panels expose it — but the gateway's local API attribute `curtainDir` is exactly that parameter:

| Attribute | Meaning | Values |
|-----------|---------|--------|
| `curtainDir` | Motor direction | `0` = normal, `1` = reversed |

The write takes effect immediately and the motor re-calibrates its travel: if the direction actually changes it usually performs **one full run**; if it does not change, it only jogs slightly to acknowledge.

> ⚠️ **Important: the gateway does not persist this value.** It merely forwards `curtainDir` to the motor (`gm_down_dev_set_attr` → `attr_set_curtain_dir` → Zigbee `0xf1`) and **never writes it to its database**; the gateway's own attribute cache (`prevDevAttrList`) only tracks `curtainState` / `curtainLevel`. So a **gateway restart, power loss, or a same-named cloud push can reset the direction back to 0**. Since v0.2.1 the integration solves this with a direction watchdog (below).

**From HA**: every curtain device gets a “窗帘方向” (curtain direction) select entity with Normal/Reversed options.

- The gateway **always reports `curtainDir` as 0** (it does not read the motor's stored value), so the entity state reflects the last write.
- This is a **hardware-level** fix; the integration option “反向 - curtain” is a **software-level** fix. Enabling both cancels out — normally you want only one, preferably the direction entity so the App and hardware panels become correct too.

### Direction watchdog (persistence, v0.2.1+)

Because the gateway cannot store the value, the integration keeps the desired direction in the config entry options (`curtain_dir_overrides`) as the source of truth and re-sends it automatically:

- **on integration setup / HA restart** (after a 45 s grace period for the Zigbee network)
- **when the gateway comes back online** (a poll going from failure to success means it restarted)

It can be turned off in the integration **Options** (`方向看护`), or triggered manually:

```yaml
service: habitat.reapply_curtain_direction
# optional: only one curtain
data:
  device_uid: 0000000000000023
```

### ⚠️ After fixing the hardware direction you must also flip HA's “反向 - 窗帘”

This motor's direction setting flips **both** the motor rotation and the position-value direction. Measured (ZT21LGJ):

| `curtainDir` | Panel/App press “open” | Gateway `curtainLevel` |
|---|---|---|
| `0` (as installed, reversed) | physically **closes** ✗ | `0` = physically closed |
| `1` (corrected) | physically **opens** ✓ | `0` = physically open |

Therefore:

- The Habitat App displays `(255 - level) / 255` (**inverted**), so once corrected the App is right in both button direction and percentage;
- This integration does **not** invert by default, so **after correcting the hardware direction the HA position and open/close become inverted (open = 0%)**;
- Fix: tick “反向 - 窗帘” for those covers in the integration **Options**. In other words the hardware fix and the HA software inversion are **not alternatives** — after fixing the hardware you must enable the HA inversion (before the fix the relationship was the opposite).

> Measured: `curtainState=0` (close) → level 254 → physically closed; `curtainState=1` (open) → level 0 → physically open.

Re-sending when the direction is already correct makes the motor **jog slightly** to acknowledge — that is expected.

**Outside HA** (script shipped in this repo):

```bash
# list all curtains on the gateway
python3 tools/set_curtain_direction.py --host 192.168.1.100 --list

# set reversed (1) / restore normal (0)
python3 tools/set_curtain_direction.py --host 192.168.1.100 \
    --device 0000000000000023 --direction 1
```

The script reads `gatewayPwd` from the gateway's `getgatewayproperties` (that endpoint needs no authentication — see the security note below).

**How it works**: the gateway maps `curtainDir` to manufacturer-specific command `0xf1` of the Zigbee Window Covering cluster (0x0102); `curtainState` maps to the standard Up/Open(0x00)/Down/Close(0x01)/Stop(0x02) commands and `curtainLevel` to Level Control Move to Level. The open/close direction is decided by `curtainDir` inside the motor, independent of the App/gateway — which is why a software-only inversion in HA cannot fix the App or the panels.

> ⚠️ **Security note**: the gateway's `/gateway/getgatewayproperties` returns `gatewayPwd` with no authentication, and `/gateway/setDeviceAttribute` only needs the static key plus that password to control devices. In other words, **anyone on the same LAN can read the password and control your Habitat devices**. If that matters to you, put the gateway on a separate VLAN / IoT network.

## ⚠️ Panel buttons and smart light controller power (important correction)

### Symptom

“The lights in room X suddenly show up as **unavailable** and never recover” - typically **right after someone pressed a panel button**.

### Cause: on some models the button is hard-wired to the panel's own relay

Panels carry two relevant fields:

| Field | Meaning |
|---|---|
| `bindRelayList` | The button **output binding table** - whether a button has any output, and which outputs |
| `ownGroupList` | Which Zigbee **groups the panel belongs to** |

On some models (e.g. the 2-gang switch `ZSW5GGJ`) the button is **hard-wired to the panel's own relay**. When such a panel drives an **independent smart light controller** (a mains-powered CCT light/strip), pressing the button **also cuts the controller's power** - the controller survives on its capacitors for **about 7 minutes** before the gateway marks it offline, and then stays offline.

> Measured timeline (bedroom downlight):
> ```
> 18:55:33  button pressed, relay state6: 1→0, light goes out
> 19:00:22  controller online=True (5th minute - still running on capacitors)
> 19:03:33  controller online=False (offline after ~7 minutes)
> ```

### ❌ Important correction: do **not** write an empty array to `bindRelayList`

v0.3.7 implemented “automatically write `bindRelayList` empty to decouple the relay”. **That turned out to be wrong**:

> After the empty write the panel button has **no output at all** - it no longer drives the relay, but the original “button → Zigbee multicast to the lights” stops working too. The button becomes completely dead and only a factory reset brings it back.

The exact semantics of `bindRelayList` are **not fully verified**. It clearly affects the button's output behaviour, and an empty array does **not** mean “switch to software control”. Measured outcomes differ: on some panels an empty write leaves the button with no output (bedroom 2-gang switch), while on others the button keeps working (kitchen 2-gang switch). Treat it as a field with **unknown purpose and unknown risk**.

The feature is therefore **disabled by default from v0.3.8** (it remains in the options, flagged as dangerous, only for cases where the panel's buttons can genuinely be sacrificed).

### What actually works

| Option | Description | Cost |
|---|---|---|
| **① Rewire** (recommended) | Move the light/controller feed from the panel's relay output to a **permanent live** (or bridge the two). The button still actuates the relay, but it drives nothing | A 5-minute job for an electrician |
| **② Use a panel whose buttons are not wired to relays** | **5-in-1 panels** and **4-button scene switches** never drive their relays from a button - they only multicast | Requires a different panel |
| **③ Sacrifice that panel's buttons** | The v0.3.7 approach: write `bindRelayList` empty. No more power cut, but the buttons are **dead** | Only sensible if the room has a 5-in-1 panel / scene switch to control the lights instead |
| **④ Ask the installer** | They have the engineering tool (the app's “add device” entry is vendor-only too) | Requires contacting them |

### How to tell whether a panel's button drives its relay

Press and hold the button and watch the gateway attributes `state0`–`state6`:

- **Values change** → the button drives the relay (the model that needs handling)
- **Values unchanged** → the button does not drive a relay (5-in-1 panel / scene switch), nothing to do

Listening also works: is there a relay click?

## Cloud devices: the 4-in-1 water processor (cloud login required)

Some devices are **not on the Zigbee gateway** and only exist in the Habitat cloud - the one
measured here is the 4-in-1 water processor (`SHX-ECL1-V1`: filtration + softening + RO +
heating). The local gateway API (`/gateway/*`) only exposes Zigbee devices, so these devices
have to go through the **vendor cloud API**.

### Enabling it

1. Settings -> Devices & Services -> Habitat -> **Configure**
2. Tick **Enable cloud account**, enter the phone number, then tick **Log in / re-login now**
3. Submit; an SMS code is sent (iOS autofills it) - enter it to finish

The cloud device then appears as its own device in HA (named after the cloud record, with the
room coming from the cloud as well).

### Entities (read-only)

Raw/ purified TDS (ppm), softener and RO flow rates, remaining and total softened water,
three filter-life percentages, raw-water hardness, running state, regeneration interval and
time, and an alarm text.

> **Why no control entities**: all 16 attributes are read-only (`control_cd=1`, versus `3` for
> writable light attributes). The vendor exposes no control commands for this device.

### Login lifetime

The cloud has **no token refresh endpoint**; when the token expires a new SMS login is
required. The integration triggers HA's re-authentication flow in that case, and gateway
devices keep working.

## Troubleshooting

### Log shows “blocking call to import_module” or integration path is habitat-homeassistant

The integration **folder name must be `habitat`** (same as the manifest domain), not `habitat-homeassistant`. If logs still reference `custom_components.habitat-homeassistant`, HA is loading from the old path.

**Fix (do all steps):**

1. **Use only the correct folder**: Under `custom_components/` keep only **`habitat`** with all .py files, manifest.json, translations, etc. If **`habitat-homeassistant`** exists, **delete that entire folder** (do not just rename).
2. **Re-add the integration**: **Settings → Devices & services → Integrations**, remove “栖息地智能家庭”, then add it again and enter gateway details.
3. **Restart Home Assistant.**

The integration sets `"import_executor": true` in `manifest.json` to reduce event loop blocking warnings.

### Cannot connect to gateway

1. Ensure the Home Assistant host and Habitat gateway are on the same network
2. Check the gateway IP
3. Try `ping <gateway-ip>`

### Lights become unavailable after a button press and never recover

The panel button is **hard-wired to the panel's own relay**, so a press cuts the smart light controller's power - see “[Panel buttons and smart light controller power](#-panel-buttons-and-smart-light-controller-power-important-correction)” above.

Do **not** use `habitat.reapply_panel_decouple` to “decouple” it - measured to leave the button **completely dead** (disabled by default since v0.3.8). The correct fix is to **rewire** (move the controller to permanent live) or use a panel whose buttons are not wired to relays.

To restore the controller's power temporarily: press the panel button once so the relay closes again, or power-cycle that circuit.

### Device not online

1. Confirm the device is online in the Habitat app
2. Restart the gateway
3. Reload the integration

## Development

> 📖 **See [GATEWAY.md](GATEWAY.md) for the reverse-engineered gateway API reference** - endpoint list, the two attribute-downlink handler naming schemes (`attr_set_<name>` / `privAttr_<name>_down`), the array attribute writing pitfall, the group API and debugging methods.

### Local development

Clone or copy this repo into `custom_components/habitat/`, then restart HA or reload the integration after changes. Enabling HA developer mode helps with logs.

### Adding new device types

Add new model mappings in `const.py` in `MODEL_PLATFORMS` and the relevant `*_MODELS` lists.

## Changelog

### v0.5.3 (2026-12-04)

**Comprehensive quality audit fixes + AC mode & auto-fan fixes**

1. **Fix AC modes (Cool/Heat/Dry/Auto/Off) and auto fan speed (`climate.py`, `control.py`, `cloud.py`)**:
   - Previously `HabitatClimate` only exposed `[HVACMode.HEAT_COOL]`, lacked `async_set_hvac_mode()`, wrote `airCond3Mode=2` (Heat!) when setting fan to auto, and misread `airCond11Fanlevel=11` as `off`.
   - Now supports `OFF`, `COOL`, `HEAT`, `DRY`, `HEAT_COOL`, `TURN_ON`/`TURN_OFF` with dual local/cloud fallback (`air_conditioning/aircond_mode_command`), fixes `airCond11Fanlevel=11` for auto fan, and drops removed `_enable_turn_on_off_backwards_compatibility`.
2. **Fix P0 runtime crashes & HA 2025/2026 compliance**:
   - Added `async_turn_on` / `async_turn_off` to `HabitatHumidifier`.
   - Added `FanEntityFeature.TURN_ON | TURN_OFF`, `**kwargs` on `async_turn_off`, and `_attr_speed_count = 6` to `HabitatFan`.
   - Replaced invalid `via_device_id` with `via_device=(DOMAIN, gateway_identifier)` across all 9 platforms and unified `DeviceInfo.model` per physical device.
   - Switched PM2.5/PM10 units from Greek `μg/m³` (U+03BC) to `CONCENTRATION_MICROGRAMS_PER_CUBIC_METER` (`µg/m³`, U+00B5), hours to `UnitOfTime.HOURS`, and added `SensorStateClass.MEASUREMENT` to environmental sensors.
3. **ConfigFlow, translations, privacy & lifecycle hygiene**:
   - Mapped all ConfigFlow/OptionsFlow errors to standard translation keys, added gateway `uid` deduplication, removed the dead `_no_covers` field, added `strings.json`, and completed all `zh-Hans`/`en` field labels and `{msg}` descriptions.
   - Masked `pwd`/`key` in `api.py` debug logs, migrated `climate`/`fan`/`humidifier`/`number` to `DebouncedRefresher`, cancelled background tasks and removed services on last-entry unload, sanitized `data-samples/searchDeviceConditionByHome.json`, and set `integration_type: "hub"`.

### v0.5.2 (2026-12-04)

**Fix `TypeError` crash on initial integration setup**

- Removed the invalid `description` keyword argument passed to `async_show_form()` in `config_flow.py`'s `async_step_user`, which caused a `TypeError` for new users adding the integration.
- Moved the hostname / DHCP reservation hint to `config.step.user.description` in `translations/zh-Hans.json` and `translations/en.json`.

### v0.5.1 (2026-12-04)

**Fix light/switch state snap-back and lag, speed up local gateway requests, and fix curtain inversion / watchdog conflicts**

1. **Eliminate state snap-back & 30s sluggishness**:
   - All gateway entities now subscribe directly to coordinator updates (`should_poll = False`) via `HabitatAvailabilityMixin`, pushing updates to HA and HomeKit Bridge immediately instead of waiting up to 30 seconds for platform polling.
   - Fixed the uncancelled `_delayed_refresh()` race in `light.py` and `switch.py` using monotonic `_control_seq` and expected-state optimistic guarding so stale gateway cache values never bounce an already-off light back to "on".
2. **Faster local control & lower gateway load**:
   - `HabitatAPI` now reuses HA's shared `aiohttp.ClientSession` (TCP Keep-Alive).
   - Added `DebouncedRefresher` to coalesce bursts of post-control refreshes into a single gateway poll.
   - Reduced post-move curtain polling from `0.5s x 60` to `3.0s x 10` (and cancel on stop).
3. **Fix curtain inversion loss & hardware direction watchdog conflict**:
   - Fixed `config_flow.py` to deduplicate covers, freeze the form's `{field_key: uid}` mapping across render/submit (preventing background area/name changes from wiping `inverted_cover_uids`), and preserve offline cover selections.
   - Switched option reload to standard `entry.add_update_listener` with a reload-fingerprint check so options are always persisted before reload without triggering reload loops on internal metadata cache writes.
   - Defaulted `curtain_dir_watchdog` to `False` and added an "Unmanaged" (`不接管`) option to `select` so hardware `curtainDir` rewrites never override software inversion unless explicitly enabled.

### v0.5.0 (2026-11-29)

**Switch & panel entity cleanup + automatic cloud room/name/label sync + dual control path (local primary, fast cloud fallback)**

1. **Fix switch/panel entity bloat (Phase 1)**
   - Fixed the inverted boolean bug in `switch.py` where `hidden_by_default` was passed as `entity_registry_visible_default`, and added `ZWN04GJ` (gateway model for 4+1 panels) to the hidden-by-default set.
   - Eliminated phantom channels (`state2/3/4` on 2-gang `ZSW5GGJ` switches, bogus `state0` on stateless `CUN01GJ` scene switches) by only creating entities for `state<N>` attributes that actually exist.
   - Smart default enablement: only enable real relay channels driving ordinary lights (via cloud `LI02` or local group membership); disable scene/5-in-1 switch channels, auxiliary channels, smart-light relays, duplicate `number` entities, and non-main-panel `humidifier` entities by default (`entity_registry_enabled_default=False`) for newly registered entities while leaving existing users' entities untouched.
2. **Automatic cloud metadata sync with strict non-overwrite protection (Phase 2)**
   - Pulls all home devices in one cloud call to auto-assign HA Areas (`room_name`), real device names, ordinary-light channel names (`LI02`), and additive product-type labels.
   - Never overwrites user-assigned `area_id`, `name_by_user`, or devices with manually renamed entities; never modifies `unique_id` or `entity_id`.
   - Persists metadata cache in config entry options so users can run a one-time import and then disable cloud login (avoiding single-session kicks with the mobile app).
   - Added `habitat.sync_cloud_metadata` service with `dry_run` preview support, plus read-only `anti_freeze_state` sensor for cloud floor heating (`UH01`).
3. **Dual control path: local first with fast automatic cloud fallback (Phase 3)**
   - Added `HabitatControlRouter` covering lights, `LI02` switches, covers, AC, and fresh air/humidity.
   - Uses fast local timeouts (1.5s connect / 3.5s total) when fallback is enabled plus a per-gateway circuit breaker (2 failures -> 45s open, zero-delay cloud routing during cooldown, automatic local recovery).
   - Cloud availability fallback keeps entities controllable when local gateway HTTP is temporarily unreachable but cloud reports online.

### v0.4.0 (2026-11-26)

**Cloud device support: the 4-in-1 water processor**

Some devices are **not on the Zigbee gateway** and only exist in the vendor cloud. The one
measured here is the 4-in-1 water processor (`SHX-ECL1-V1`: filtration + softening + RO +
heating), which the local gateway API cannot see at all.

- New **cloud account** option: phone number plus SMS code, with the token stored in the entry
- A separate cloud coordinator (60 s by default, configurable) that is **fully isolated** from
  the gateway coordinator, so cloud problems never affect lights, covers or switches
- 14 read-only sensors: raw/purified TDS, softener and RO flow, remaining and total softened
  water, three filter-life percentages, raw-water hardness, running state, regeneration
  interval/time and an alarm text
- Expired tokens trigger HA's **re-authentication** flow (the cloud has no refresh endpoint)
- All 16 attributes are read-only (`control_cd=1`) and the vendor exposes no commands, so these
  are sensors only

**Measured details** (documented in `GATEWAY.md`): the cloud sits behind an Aliyun WAF that
requires the app's User-Agent - without it requests "succeed" while no SMS is ever sent. The TLS
certificate is valid, so no verification bypass is needed.

### v0.3.9 (2026-09-28)

**Safe panel-button decoupling + a new gateway-ownership diagnostic**

Full end-to-end testing (cross-checked through the vendor API and gateway logs) has
settled how a panel button actually works:

| What a button can do | Determined by |
|---|---|
| (1) directly actuate the panel's own relay (cutting the controller's power) | whether the relay is listed in `bindRelayList` |
| (2) multicast to a Zigbee group (controlling smart lights) | `ownGroupList` **plus the group existing on the gateway the panel is actually on** |
| (3) report the button event to the gateway | `stateN` / `sceneLp*` |

(1) is the factory default. Writing `bindRelayList = "[]"` leaves only (2) - **but only if the group is valid**: if the group lives on another gateway the empty write leaves the button with no output at all. That is exactly what happened during the v0.3.7 episode.

**Changes**

1. Panel-button decoupling is now **safety-checked**: `[]` is only written when the panel's own gateway really does hold its button groups; otherwise it is skipped with a logged reason, making a dead button impossible by construction.
2. Group reads now walk **every gateway's own group list**. Previously only the primary gateway was queried, missing child-gateway groups (groups are stored per gateway), which is part of why that trap stayed hidden for so long.
3. **New diagnostic**: checks whether each panel's button groups live on the gateway that panel actually belongs to. Runs automatically on startup and after a gateway reconnect (warn only, never modifying anything), and can be called manually via `habitat.diagnose_panel_bindings`.
4. Option and service descriptions rewritten around the measured behaviour.

**Why upgrade**: this diagnostic detects the "cloud-recorded gateway != actual gateway" case - the cloud only delivers configuration to the gateway it has recorded, which shows up as the app spinning for about ten seconds and then failing to save, with the panel stuck on its factory behaviour (button cuts the controller's power, controller drops offline minutes later). Two devices in this home were found to be affected.

### v0.3.8 (2026-09-27)

**⚠️ Important correction: the v0.3.7 "panel button decoupling" writes the buttons dead; it is now off by default**

v0.3.7 treated `bindRelayList` as a "button -> relay" switch and wrote it as an empty array whenever a panel drove an independent smart light controller. **That understanding was measured to be wrong**:

> `bindRelayList` is the button's **output binding table**, not a standalone "button -> relay" switch. Written empty, the button has **no output at all** - it no longer drives the relay, but the original "button -> Zigbee multicast to the lights" stops working too. The button becomes completely dead and only a factory reset brings it back.

So the operation does **not** "switch the button to software control" - it **destroys the button**. The user confirmed: the 5-in-1 panels are fine (their buttons were never wired to relays), and only the panels that were written empty lost their buttons.

**Changes in this release:**

- The "panel button decoupling" option is now **off by default**, and is labelled a **dangerous operation** in the UI and in the code comments (only for cases where the panel's buttons can genuinely be sacrificed)
- The `habitat.reapply_panel_decouple` service is kept, but it only runs automatically when the option is explicitly enabled
- Documentation corrected across the board: both READMEs, `GATEWAY.md` and the case record

**So how do you keep the button working without cutting the controller's power?** There is no software solution:

1. **Rewire** (recommended): move the light/controller feed from the panel's relay output to a **permanent live**; the button still actuates the relay but it drives nothing
2. **Use a panel whose buttons are not wired to relays**: 5-in-1 panels / 4-button scene switches only multicast
3. **Sacrifice that panel's buttons**: write `bindRelayList` empty - no more power cut, but the button dies
4. Ask the installer for their engineering tool

**To tell whether a panel's button drives its relay**: press and hold it and watch `state0`-`state6` on the gateway, or listen for a relay click.

### v0.3.7 (2026-09-27)

**New: panel button decoupling watchdog - panel buttons no longer cut smart light controller power**

Habitat's smart panels carry two independent bindings in firmware:

1. **Group binding** - the button multicasts to a Zigbee group (`ownGroupList`)
2. **Relay binding** - the button directly actuates the panel's own relay (`bindRelayList`, purely local)

When a panel's load is an **independent smart light controller** (a mains-powered CCT light/strip), binding 2 is redundant and harmful: pressing the button also cuts the controller's power, so it runs on its capacitors for a few minutes and then drops off the network (seen as "the light suddenly became unavailable" and staying that way).

The integration now detects these panels and clears their relay binding:

- **Criterion**: whether any Zigbee group owned by the panel lists the panel itself as a member.
  - Not a member -> load is an independent smart controller -> decouple (button only multicasts)
  - Is a member -> the load *is* the panel's own relay output (a dumb light) -> keep it (switching the relay is the only way to control that light)
- **When**: on integration startup, after a gateway reconnect (firmware updates/resets clear the panel-local relay binding), or manually via the `habitat.reapply_panel_decouple` service
- **Can be disabled** in the integration options (enabled by default)

**Gateway pitfalls found and documented in the code**:

- `bindRelayList` must be written as the **string** `"[]"`, not a JSON array. The array form does reach the device, but the gateway crashes while building the HTTP response (500), and repeated attempts **wedge its HTTP service** (observed ~1 minute of total unresponsiveness). The string form returns 200, sends the same empty array, and is not subject to the "skip if unchanged" rule, so one request suffices.
- A dry run also showed the main gateway's device list already includes child-gateway devices; duplicates are now filtered so each panel is written once.

### v0.3.6 (2026-09-27)

**Fix: a device that joins after the integration started never gets entities (a manual reload was required)**

Platforms only build entities from `coordinator.data` at setup time, so a device that joins later (Zigbee commissioning, rejoining after a panel factory reset, power-cycling back onto the network, ...) never gets entities - HA keeps only a `restored` placeholder.

Real case hit here: after the bedroom 2-gang panel was reset by a button combo and rejoined, all 7 of its HA entities had no state and only a manual integration reload brought them back.

Fix: the coordinator listener (which already keeps polling alive since v0.3.1) now also diffs the device UID set and **automatically reloads the integration once when a new device appears**, so the platforms create its entities. A 5-minute cooldown prevents reload loops when a device flaps.

### v0.3.5 (2026-09-27)

**Fix: entities were not created while a device was offline, so they stayed "unavailable" forever after the device came back**

Every platform filtered entities by `online` at creation time:

```python
if model in LIGHT_MODELS and online:      # light.py; switch/cover/sensor/... too
    ...create entity...
```

Real-world consequence: after a firmware update, a room's 4-in-1 panel started **cutting power** to its light controller (`ZBW4CGJ` strips). The gateway marked those lights `online=false`. When the integration next reloaded, those lights were **never created** and HA kept only a `restored` placeholder. After the user re-powered the controller and the lights came back online, HA still showed them as unavailable — until another integration reload.

On top of that, no entity defined `available`, so availability was decided entirely by the online state at creation time.

Fix:

- create entities **unconditionally** (no more `online` filter at setup)
- new `helpers.HabitatAvailabilityMixin` provides a dynamic `available`:

  ```python
  @property
  def available(self) -> bool:
      return bool((self._device_data or {}).get("online", True))
  ```

  An offline device reports `unavailable` truthfully, and **recovers automatically on the next poll** when it comes back — no reload needed.

### v0.3.4 (2026-09-27)

**Added: configurable poll interval (default 60s -> 15s) to reduce light/switch state lag**

The gateway's local API has **no push or long-poll endpoint** (probing 20 candidates such as `subscribe`/`notify`/`poll`/`getevent` all returned 404; only `getgatewaydevice` works), so changes made from a **physical switch, panel or the Habitat App** can only be noticed by polling. The interval used to be a fixed 60 seconds — 30 s average lag, 60 s worst case, which is exactly "the light is on but HA shows off, then it catches up half a minute later".

The interval is now selectable in the integration options (**5 / 10 / 15 / 30 / 60 / 120 s**, default **15 s**). The device list is ~85 KB and takes ~0.26 s, so 15 s is cheap; raise it to save traffic.

### v0.3.3 (2026-09-27)

**Fix: `curtainLevel <= 100` was misinterpreted as a percentage**

`cover.py` contained this heuristic:

```python
if 0 <= level <= 100:
    level = int((level / 100) * 255)
```

But the gateway's `curtainLevel` is a plain **0-255** value (observed 0 / 5 / 7 / 122 / 191 / 254 / 255), and both the local API and the Habitat App use 0-255. Every raw value <= 100 was therefore rescaled and the position came out wrong:

| gateway level | real opening | old display | correct |
|---|---|---|---|
| 5 | 98% | 95% | 98% |
| 50 | 80% | **50%** | 80% |
| 100 | 61% | **0%** | 61% |

The heuristic has been removed; the value is used as 0-255 directly.

### v0.3.2 (2026-09-27)

**Fix: a fully-open curtain always showed as closed in HA (`curtainLevel = 0` treated as missing)**

The gateway's `curtainLevel` only has a `value` field (no `valueStr`), and `cover.py` did:

```python
raw = attr.get("value") or attr.get("valueStr")
```

`curtainLevel = 0` means **fully open**, but `0` is falsy, so `raw` became `None` and the update was **skipped** — the entity kept its previous `_level`. Once a curtain reached fully open, its HA position/state stuck at the old value (typically "physically open, HA shows closed").

Measured (study, a curtain with normal direction): command "close" → gateway level **254**; command "open" → level **0**. The vendor's level semantics (0=open / 255=closed) are the **opposite** of HA's position semantics (0=closed / 100=open).

Fix:

- `cover.py` now uses `is None` (light.py already did; switch.py's channel-name parsing fixed too)
- Confirmed as a consequence: **every curtain needs "反向 - 窗帘" ticked** in the integration options; that is unrelated to the motor direction `curtainDir` (a different setting, only needed for rooms that were installed reversed)

### v0.3.1 (2026-09-27)

**Fix: every entity stopped updating after the integration loaded (critical)**

`DataUpdateCoordinator._async_refresh()` only schedules the next refresh when there are listeners:

```python
if not auth_failed and self._listeners and not self.hass.is_stopping:
    self._schedule_refresh()
```

This integration's entities are plain entities (they read `coordinator.data` in `async_update`) and never call `async_add_listener`, so `_listeners` stayed empty — **the coordinator did exactly one initial fetch and then stopped polling forever**. Symptom: after load/reload every sensor, switch and light keeps the value it had at that moment, and only devices you actively command (e.g. covers) update occasionally via `async_request_refresh()`.

Long-standing architectural issue, unrelated to the curtain-direction work. Fixed by registering a no-op listener at setup so periodic polling actually runs.

Also:

- call `coordinator.async_shutdown()` on unload; use `pop(..., None)` when clearing `hass.data`
- deprecated `via_device` → `via_device_id` (HA 2027.8 removes the old parameter)
- deprecated `CONCENTRATION_PARTS_PER_MILLION` → equivalent `"ppm"` string

### v0.3.0 (2026-09-27)

- **HACS custom repository support**: added `hacs.json` (`content_in_root`), `brand/icon.png` and `issue_tracker` in the manifest; README now documents HACS install/upgrade

### v0.2.3 (2026-09-27)

- Docs: `curtainDir` flips both the motor rotation and the position-value direction, so **after fixing the hardware direction you must tick “反向 - 窗帘”** or HA's position and open/close become inverted (with the measured mapping)

### v0.2.2 (2026-09-27)

- Migration: a direction that only lived in the entity state (v0.2.0) is back-filled into the config entry options, so the watchdog works right after upgrading without re-selecting

### v0.2.1 (2026-09-27)

- **Curtain direction persistence**: the gateway does not store `curtainDir` (it only forwards it to the motor), so the direction can be reset by a gateway restart / power loss / cloud push. The integration now keeps the desired direction in the config entry options and re-sends it **on setup** and **when the gateway comes back online**
- New `habitat.reapply_curtain_direction` service (optionally for a single `device_uid`) and a `方向看护` watchdog toggle in the integration options
- Docs: the full evidence chain for the non-persistence and the cloud-override analysis

### v0.2.0 (2026-09-27)

- New “curtain direction” select entity: writes the gateway `curtainDir` attribute, a **hardware-level** fix for curtains installed the wrong way (the app and the hardware panels become correct too)
- New `tools/set_curtain_direction.py`: standalone CLI to list curtains and read/write the motor direction
- Docs: how the direction works, the gateway → Zigbee mapping (`curtainDir` → Window Covering 0x0102 manufacturer command `0xf1`) and the gateway password exposure note

### v0.1.0 (2026-03-07)

- Initial release: lights, switches, covers, sensors
- Later: 5‑in‑1 Climate/Humidifier/Fan/Number, floor heating state, multiple gateways, scene/5‑in‑1 switches hidden by default, English translations (e.g. Fresh Air)

## License

MIT License

---

*This integration is not officially affiliated with Habitat Smart Home; it is developed by the community.*
