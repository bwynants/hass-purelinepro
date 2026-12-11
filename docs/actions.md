# Actions

## In short

- **`novy_pureline_pro.send_command`** sends a raw command frame to the hood, for commands that have no entity yet and for exploring the protocol.
- **It can return the hood's reply**, decoded where the integration understands it.
- **The frame is sent as-is.** Only send commands you understand.

## `novy_pureline_pro.send_command`

Sends a raw command frame (`[command;arg1;arg2;...]`) to the hood. Available from version 1.2.0.

> ⚠️ The frame is sent as-is, without any check on what it does. Only send commands you understand.

| Field | Required | Description |
| --- | --- | --- |
| `command` | yes | Command ID (0–999), for example `10` (power), `28` (fan speed), `400` (status). |
| `args` | no | List of integer arguments, for example `[1, 75]`. Defaults to none. |
| `config_entry_id` | no | The hood to send to. Can be left out when only one hood is configured; required when several are loaded. |
| `refresh` | no | Request a status report afterwards so the entities update. Defaults to `true`; skipped when the command itself is the status request (`400`). |

Example, sending the frame `[28;1;75]`:

```yaml
action: novy_pureline_pro.send_command
data:
  command: 28
  args: [1, 75]
```

### Response

The action optionally returns a response: use `response_variable` in a script or automation, or tick **Return response** in **Developer tools → Actions**.

| Key | Description |
| --- | --- |
| `frame` | The frame that was sent, for example `[28;1;75]`. |
| `reply` | The hood's reply to the command, see below. |
| `refreshed` | Whether a status report was requested afterwards. |
| `state` | The integration's state for the hood after the call. |

`reply` describes the first notification the hood sends back, in one of three forms:

| `type` | Other keys | Meaning |
| --- | --- | --- |
| `ack` | `raw`: the ACK content, for example `1;1;1` | The hood acknowledged the command with an ASCII frame. |
| `status` | `raw`: the packet in hex, `state`: the decoded values | The hood answered with a status packet the integration can parse (for example after command `400`). |
| `unknown` | `raw`: the packet in hex | The hood answered with a packet the integration does not recognise. Useful when exploring the protocol. |

Example response:

```yaml
frame: "[28;1;75]"
reply:
  type: ack
  raw: "1;1;1"
refreshed: true
state:
  ...
```

### Errors

The call fails when the hood cannot be found, is not loaded or not connected, or does not reply within the request timeout.
