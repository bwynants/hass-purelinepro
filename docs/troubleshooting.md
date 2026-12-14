# Troubleshooting

## In short

- **The hood is not discovered**: check that a Bluetooth adapter or an ESPHome Bluetooth proxy is in range, and that the hood is powered.
- **The hood advertises under another name**: add it by MAC address; see [Configuration](configuration.md#a-novy-hood-with-another-name).
- **For anything else**, switch on debug logging and look at the frames sent and received.
- **Connection problems** are logged only once the hood has been unreachable for 5 minutes, with one more line when it is back. Shorter dropouts, which a Bluetooth proxy has many times a day, are in the debug log only.
- **A hood that is connected but does not answer** is logged the same way: once after 5 minutes, and once more when it answers again. Single missed status requests are in the debug log only.

## Debug logging

Add this to `configuration.yaml` and restart Home Assistant:

```yaml
logger:
  logs:
    custom_components.novy_pureline_pro: debug
```

The debug log shows:

- Bluetooth advertisements and connection state changes
- every command frame sent (e.g. `TX: [28;1;75]`)
- acknowledgements received (e.g. `ACK: [1;1;1]`)
- raw packets in hex (e.g. `Packet len 16 payload: 020a00...`)
- poll loop events and status-cycle milestones
- reconnect attempts and failures
