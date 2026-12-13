# Habitat Smart Home – Home Assistant Integration

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![HA Version](https://img.shields.io/badge/Home%20Assistant-2024.1%2B-green)](https://www.home-assistant.io/)
[![Release](https://img.shields.io/github/v/release/helixzz/habitat-homeassistant)](https://github.com/helixzz/habitat-homeassistant/releases)

[简体中文](./README.md) | English

Connect your **Habitat (栖息地)** smart home system to Home Assistant with **local LAN control** (fast, cloud-independent, HomeKit-ready), plus an optional cloud link for **automatic room & device naming**, **4-in-1 water processor monitoring**, and **local-first with fast cloud fallback**.

---

## Supported Devices

| Device | Capabilities | Transport |
|---|---|---|
| Color-temp Lights (CCT) | On/Off, Brightness, **Smooth Firmware Transitions** (on by default; configurable) | Local (+ cloud fallback) |
| Smart Switches (1/2-gang) | Ordinary-light relay On/Off (unused/smart-light channels auto-cleaned) | Local (+ cloud fallback) |
| Motorized Curtains | Open/Close/Stop, Position, Software Inversion & Hardware Direction | Local (+ cloud fallback) |
| Air Conditioner (5-in-1 Panel) | Off / Cool / Heat / Dry / Heat-Cool, Target Temp, 1–6 & Auto Fan | Local (+ cloud fallback) |
| Fresh Air & Humidifier (Main Panel) | On/Off, Speed 1–6 / Auto + **Fresh Air Gear** selector, Humidifier Switch & Target Humidity, Filter Hours | Local (+ cloud fallback) |
| 5-in-1 Environment Sensors | Temperature, Humidity, PM2.5, PM10, CO₂, AQI, Floor Heating State | Local |
| Gas Alarm | Alarm State, Gas Concentration | Local |
| 4-in-1 Water Processor (`SHX-ECL1-V1`) | 14 read-only sensors (TDS, flow, usage, 3 filter lives, hardness, etc.) | Cloud |
| Multi-Gateway (Primary + Child) | Automatic per-device gateway routing | Local |

---

## Quick Installation (HACS Recommended)

No command line needed — 4 steps and one-click future updates:

1. Make sure [HACS](https://hacs.xyz/) is installed in Home Assistant.
2. Click the button below to add this repository (or open **HACS → ⋮ → Custom repositories**, enter `https://github.com/helixzz/habitat-homeassistant`, category **Integration**):

   [![Add to HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=helixzz&repository=habitat-homeassistant&category=integration)

3. Search for **Habitat** in HACS and click **Download**.
4. **Restart Home Assistant**.

> Prefer manual installation without HACS? See [Installation & Credentials Guide](docs/installation.md).

---

## Quick Setup

### Step 1: Add your Habitat Gateway

1. Go to **Settings → Devices & Services → Add Integration**.
2. Search for **Habitat Smart Home** (`栖息地智能家庭`) and enter your primary gateway **Host/IP, UID, API Key, and Password**.
   - Need help finding your gateway credentials or adding a child gateway? See [docs/installation.md](docs/installation.md).

### Step 2: Optional — Auto-Sync Rooms & Real Device Names

The local gateway API does not expose room assignments or custom device names (all lights appear as `CCT Lights`). To skip sorting dozens of devices by hand:

1. Open **Settings → Devices & Services → Habitat → Configure**.
2. Enable **Cloud account**, enter your mobile number, tick **Log in / re-login now**, and submit the SMS code.
3. Rooms (HA Areas), real device names, ordinary-light channel names, and product labels are synced automatically — **filling blanks only and never overwriting your manual edits**.

> 💡 **Single-session note**: Habitat Cloud allows only one active login per phone number (logging in via HA logs out the mobile app). If you only want room/name sync, simply uncheck **Enable cloud account** once synced — cached metadata stays saved locally. For always-on water processor monitoring or cloud fallback, add a dedicated family member phone number in the Habitat app. See [docs/cloud.md](docs/cloud.md).

---

## Documentation

| Guide | Topics |
|---|---|
| 📖 [Installation, Credentials & Multi-Gateway](docs/installation.md) | HACS & manual setup, finding gateway credentials, child gateways, polling tips |
| ☁️ [Cloud Sync, Water Processor & Dual Control Path](docs/cloud.md) | Non-destructive area/name/label sync, `sync_cloud_metadata` dry-run, water sensors, circuit-breaker cloud fallback |
| 🪟 [Motorized Curtain Direction](docs/curtain.md) | Software inversion vs hardware `curtainDir`, watchdog, CLI tool |
| 🔘 [Smart Switch Panels & Smart Light Power](docs/panel-buttons.md) | Relay decoupling, gateway-mismatch diagnostics, switch entity cleanup |
| 🛠️ [Troubleshooting](docs/troubleshooting.md) | Connection issues, responsiveness, curtain direction, AC modes, SMS codes |
| 📝 [Full Changelog](CHANGELOG.md) | Complete release history from `v0.1.0` onward |
| 🔧 [Developer Reference: Gateway & Cloud API](GATEWAY.md) | Local HTTP endpoints, Zigbee mapping, cloud API, measured pitfalls |

---

## License

MIT License
