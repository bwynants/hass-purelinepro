# Novy Pureline Pro

A Home Assistant custom integration for the **Novy Pureline Pro** extractor hood. It talks to the hood over Bluetooth Low Energy, fully locally, with no cloud.

The protocol was worked out by reverse-engineering the communication between the official Novy app and the hood.

## In short

- **Fan, light and recirculation** from Home Assistant: fan on/off and speed, light colour and brightness, recirculate mode.
- **The remote's buttons** as entities, including *Delayed Off* with its countdown.
- **Timers and usage**: off and boost timers, the grease-filter timer and warning, operating hours of the fan and the LEDs.
- **Discovered automatically** over Bluetooth, through a local adapter or an ESPHome Bluetooth proxy.
- **Two blueprints**: the hood follows the hob, and a reminder to clean the grease filter.
- **A raw command action** for commands without an entity and for exploring the protocol.

## Compatibility

Tested with the Novy Pureline Pro and the Novy Cloud extractor hoods.

## Requirements

- Home Assistant 2024.8.0 or later.
- A Bluetooth adapter on the Home Assistant host, **or** an [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html) in range of the hood.
- No extra Python packages: `bleak` and `bleak-retry-connector` come with Home Assistant.

## Installation

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and show this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=bwynants&repository=hass-purelinepro&category=integration)

### Marketplace (Home Assistant 2026.11 or newer, recommended)

1. Click the badge above, or open **Settings → Marketplace → Add from link** (top right; the Marketplace needs a GitHub account connected for custom repositories).
2. Add `https://github.com/bwynants/hass-purelinepro` with type **Integration**.
3. Install **Novy Pureline Pro** and restart Home Assistant.

### HACS (Home Assistant 2026.10 or older)

1. In HACS, open the overflow menu → **Custom repositories**.
2. Add `https://github.com/bwynants/hass-purelinepro` with type **Integration**.
3. Install **Novy Pureline Pro** and restart Home Assistant.

### Manual installation

1. Copy the `custom_components/novy_pureline_pro/` folder into your Home Assistant `config/custom_components/` directory (the folder name must match the integration domain).
2. Restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Getting started

1. Power on the hood. Home Assistant discovers it and shows a notification under **Settings → Devices & Services**; click **Configure** and confirm.
2. If it is not discovered, go to **Settings → Devices & Services → Add Integration**, search for **Novy Pureline Pro**, and pick the hood or enter its MAC address.
3. Add the fan and light to a dashboard.

## Documentation

| Page | What it covers |
|---|---|
| [Configuration](docs/configuration.md) | Discovery, manual set-up by MAC address, the options |
| [Entities](docs/entities.md) | Every entity, and how *Delayed Off* works |
| [Dashboard card](docs/dashboard-card.md) | The built-in card, its options, and what is on it |
| [Actions](docs/actions.md) | `send_command`: sending raw frames and reading the reply |
| [Blueprints](docs/blueprints.md) | Ready-made automations: the hood follows the hob, a grease filter reminder |
| [Troubleshooting](docs/troubleshooting.md) | Discovery problems and the debug log |
| [Development](docs/development.md) | Tests, talking to a hood without Home Assistant, the checks on GitHub |

## License

[MIT](LICENSE).

## Credits

Thanks to the open-source community for the tools and documentation that made this reverse-engineering possible.
