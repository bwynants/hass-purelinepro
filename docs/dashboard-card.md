# Dashboard card

## In short

- **The card comes with the integration.** There is no dashboard resource to add: edit a dashboard, **Add card**, and pick **Novy Pureline Pro**.
- **It needs no entity ids.** It finds the hood's entities by itself, so renamed entities keep working.
- **It shows** the fan speed, the light, the timers that are running, and a warning when the grease filter needs cleaning.
- **It controls** the fan, the light, recirculation and the remote-style buttons.
- **After an update,** restart Home Assistant and reload the browser tab once.

## Adding and configuring it

```yaml
type: custom:pureline-pro-card
```

All options are optional and can be set in the card's visual editor:

| Option | Default | |
|---|---|---|
| `device_id` | the first hood | Which hood to show |
| `title` | the card's own name | An empty title hides it |
| `details` | `true` | `false` leaves out the fold-out part |

## What is on it

- **Header**: what is on, the minutes left before the hood switches off, and the minutes left at boost speed.
- **Fan** and **Light**: the round button switches, the slider sets the speed or the brightness; 0 switches off. The hood gets one command, when the slider is let go. The colour temperature appears while the light is on.
- **Buttons**: on/off, *Delayed Off* (highlighted while it runs), white light and ambi light.
- **Details** (folded): recirculation, the time left for the grease filter, the operating hours, and the buttons that store the current light or speed as the default or reset the filter timer. Those three ask for a confirmation.

Click a name or a measurement for its history. The card is in English and Dutch, after the language of your Home Assistant profile.
