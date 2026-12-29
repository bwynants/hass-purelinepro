# Blueprints

## In short

- **Two ready-made automations**: the hood follows the hob, and a reminder to clean the grease filter.
- **Imported separately.** Installing the integration does not install the blueprints: import each one with its button below.
- **The hob blueprint needs version 1.5.0** or later of the integration, and both need Home Assistant 2024.10 or later.

## Hood follows the hob

[![Import the blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fbwynants%2Fhass-purelinepro%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fnovy_pureline_pro%2Fhood_follows_hob.yaml)

| When | What happens |
|---|---|
| The hob goes on | The fan goes to the chosen speed and the lights go on. A fan that already runs faster is left alone. |
| The hob goes off | **Delayed Off** is pressed: the fan drops to the switch-off speed and stops when the countdown ends. The lights are dimmed. |
| The countdown ends | The lights go off. |
| The countdown is cancelled, because someone raised the fan speed | The lights go back to the cooking brightness. The hood keeps running until it is switched off by hand or the hob goes off again. |

### What you need

- **An entity that tells whether the hob is in use**: a binary sensor, a switch, or a sensor with states such as `on` and `off`. For a power sensor, create a **Threshold** helper first and pick that.
- **The hood's Fan, Delayed Off button and Delayed Off Active sensor.** The pickers only show entities of this integration; for the button, choose *Delayed Off*.

### Settings

| Setting | Default | Description |
|---|---|---|
| States that mean "cooking" | `on` | The hood starts when the hob enters one of these states. |
| States that mean "done" | `off` | Delayed Off starts when the hob enters one of these states. |
| Delay after the hob goes off | 10 s | How long the hob has to stay off first. |
| Fan speed when cooking starts | 50 % | |
| Lights | none | Lights to switch on while cooking, for example the hood's own light. |
| Brightness while cooking | 100 % | |
| Brightness during Delayed Off | 30 % | 0 leaves the lights as they are. |
| Extra actions | none | Your own actions when cooking starts, when Delayed Off starts, when it is cancelled and when the hood has stopped. |

### Good to know

- **The hood's own light and the "ambi" option.** The integration can switch the light to the ambi preset on Delayed Off (see [Options](configuration.md#options)). When that option is on, set *Brightness during Delayed Off* to 0 so the two do not both change the light.
- **A light that is switched off by hand stays off.** During Delayed Off and after a cancelled countdown, only lights that are still on are changed.
- **The lights go off when the hood stops**, also lights that were already on before cooking started.
- **When the hood is out of reach**, the automation waits up to five minutes for it to reconnect. After that the step is skipped: the fan is not started, or Delayed Off is not pressed.
- **Switching the fan off by hand** during cooking is respected: the fan is not started again, and the lights go off when the hob goes off.

## Grease filter reminder

[![Import the blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fbwynants%2Fhass-purelinepro%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fnovy_pureline_pro%2Fgrease_filter_reminder.yaml)

Sends a notification to a phone when **Clean Grease Filter** turns on, and again on the chosen weekdays for as long as the filter timer has not been reset.

The notification can carry a **Filter cleaned** button, which presses **Reset Grease Filter**.

### What you need

- **A phone with the Home Assistant Companion app.**
- **The hood's Clean Grease Filter sensor and Reset Grease Filter button.** For the button, choose *Reset Grease Filter*.

### Settings

| Setting | Default | Description |
|---|---|---|
| Title | Extractor hood | |
| Message | The grease filter needs cleaning. | |
| Add a "Filter cleaned" button | on | |
| Label of that button | Filter cleaned | |
| Repeat on | Saturday | Leave empty to be told only once. |
| Repeat at | 10:00 | |
