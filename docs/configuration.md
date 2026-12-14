# Configuration

## In short

- **The hood is discovered automatically** when Home Assistant's Bluetooth can see it; confirm the notification and you are done.
- **Otherwise add it by hand** with its Bluetooth MAC address.
- **One option**: whether *Delayed Off* also switches the light to the ambi preset.

## Adding the hood

### Automatic discovery (recommended)

If the hood is advertising and Home Assistant's Bluetooth integration can see it, a discovery notification appears in **Settings → Devices & Services**. Click **Configure** and confirm.

A Pureline Pro is recognised by its advertised name, which starts with `Pureline`. A Novy Cloud is recognised by the name `Clou` together with the service UUID `8ec90001-f315-4f60-9fb8-838830daea50`. A hood that advertises something else is not discovered automatically; add it through the manual setup below.

### Manual setup

1. Go to **Settings → Devices & Services → Add Integration**.
2. Search for **Novy Pureline Pro**.
3. If the hood is in Home Assistant's Bluetooth cache, select it from the list. The list also shows other nearby devices that offer the same Bluetooth serial service, so check the name. Otherwise select **Enter MAC address manually…** and type the hood's Bluetooth MAC address (`AA:BB:CC:DD:EE:FF`).

The config entry is keyed by the Bluetooth address; a second entry for the same address is rejected.

### A Novy hood with another name

If you have a Novy hood that advertises under another name, find its MAC address in the log with [debug logging](troubleshooting.md#debug-logging) on, and add it manually. If it works, please [open an issue](https://github.com/bwynants/hass-purelinepro/issues) with the name it advertises, so it can be added to automatic discovery.

## Options

Open the integration and click **Configure**.

| Option | Default | What it does |
|---|---|---|
| Switch light to ambi on Delayed Off | Off | When the **Delayed Off** button is pressed, also switch the light to the ambi preset, as the hood's own firmware does. Leave it off when Home Assistant controls the light itself. |
