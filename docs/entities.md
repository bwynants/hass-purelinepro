# Entities

## In short

- **One device per hood**, with a fan, a light, a recirculate switch, remote-style buttons, timer and usage sensors, and a grease-filter warning.
- **Fan and light** are the main controls: on/off and speed for the fan, colour and brightness for the light.
- **Buttons** do what the hood's remote does, such as *Delayed Off*.

## Fan

| Entity | Description |
|---|---|
| Fan | On/off and speed. |

## Light

| Entity | Description |
|---|---|
| Light | Combines the white and ambient light. Supports colour and brightness. |

## Switch

| Entity | Description |
|---|---|
| Recirculate | Switches between normal (extraction) and recirculate mode. |

## Buttons

| Entity | Description |
|---|---|
| Power Toggle | Simulates the remote's power button. |
| Delayed Off | Lowers the fan to the stored switch-off speed and starts a countdown that switches the fan off. See [Delayed Off](#delayed-off). |
| Set Default Light | Stores the current light as the default for the ambi or white preset. Does nothing when neither preset is active. |
| Ambi Light | Starts the ambi light preset. |
| White Light | Starts the white light preset. |
| Set Default Fan Speed | Stores the current fan speed as the default. |
| Reset Grease Filter | Resets the grease filter timer. |

### Delayed Off

**Delayed Off** lowers the fan to the stored switch-off speed (25 % by default, see **Set Default Fan Speed**) and starts a countdown that switches the fan off when it expires: 5 minutes normally, 30 minutes in recirculate mode. The **Off Timer** sensor shows the time left.

The countdown is cancelled, and the fan keeps running, when:

- the fan speed is raised above the switch-off speed, from the hood's buttons, the Novy app or Home Assistant;
- the fan is switched off another way;
- the hood's own stop timer becomes active.

The **Delayed Off Active** binary sensor shows how a countdown ended: when it turns off and the fan is off, the countdown ran out; when it turns off and the fan is still on, the countdown was cancelled.

The countdown survives a reload of the integration and a restart of Home Assistant. If the hood cannot be reached when the countdown expires, switching off is retried for up to an hour; after that the fan is left as it is and a warning is logged.

The hood's own firmware also switches the light to the ambi preset at that moment. In Home Assistant that is optional: see [Options](configuration.md#options).

## Sensors

| Entity | Description |
|---|---|
| Off Timer | Time left before the fan switches off, during a delayed off. Counts down in steps of 0.1 minute. |
| Boost Timer | Time left in boost mode (fan at +75 %) before the speed is lowered. |
| Grease Filter Timer | Time left before the grease filter needs cleaning. |
| LED Operating Hours | Total hours the LEDs have been on. |
| Fan Operating Hours | Total hours the fan has run. |

## Binary sensors

| Entity | Description |
|---|---|
| Clean Grease Filter | On when the grease filter needs cleaning. |
| Delayed Off Active | On while a countdown is running that ends with the fan off: a [Delayed Off](#delayed-off), from the button press until the fan is off, or the hood's own stop timer. Stays available during a Delayed Off countdown when the hood is out of reach. |
