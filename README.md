# Zero Remote — control Home Assistant from a Flipper Zero

Zero Remote turns a Flipper Zero into a remote for Home Assistant over Bluetooth. It has two parts:

- **HA Remote**, the Flipper app ([`flipper_app/ha_remote`](flipper_app/ha_remote)). It advertises while it's open and lists your entities with their live state.
- **Zero Remote**, the Home Assistant integration ([`custom_components/zero_remote`](custom_components/zero_remote)). It connects to the Flipper through whichever adapter or [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html) hears it best, sends the entities you picked, and carries out the buttons you press.

| Flipper button | Does |
|---|---|
| Up / Down | move through the list |
| OK | toggle, run a scene or script, press a button, play/pause, lock/unlock |
| Right / Left | brighter/dimmer, open/close, warmer/cooler, louder/quieter, next/previous option |
| Hold OK (waiting screen) | unpair |

The Flipper can also show sensors and binary sensors, read-only.

## Install

**Home Assistant (HACS)**

1. In HACS, open the ⋮ menu, choose **Custom repositories**, and add `https://github.com/9retirement6irk/homeassistant_flipper` as type **Integration**.
2. Download **Zero Remote**, then restart Home Assistant.

Without HACS, copy `custom_components/zero_remote` into `config/custom_components` and restart.

**Flipper**

1. Open the latest successful run of **HA Remote: build the Flipper app** under this repo's **Actions** tab.
2. Download the `.fap` that matches your firmware (official or Unleashed, release or dev).
3. Copy it to `apps/Bluetooth` on the SD card. To build it yourself, see [the app's README](flipper_app/ha_remote/README.md).

## Set up

1. Open **HA Remote** on the Flipper (Apps → Bluetooth). It shows a PIN.
2. Home Assistant discovers it. You can also go to Settings → Devices & services → **Add integration** → **Zero Remote**. Enter the PIN, then pick the entities to list.
3. Change the entities later under **Configure**. A connected Flipper updates right away.

## Notes

- Proxies must be in active mode (`bluetooth_proxy: active: true`). While the app is open, it holds one of the proxy's three connection slots.
- Flipper apps can't run in the background, so the link lasts while the app is open. Opening it also disconnects the phone app until you exit.
- If the Flipper gets unpaired, Home Assistant asks you to pair it again with a new PIN. Each entry has a **Connected** sensor.
- The link isn't encrypted, because proxies can't do BLE pairing. A shared token checked on every connection stops other devices from posing as the Flipper or as Home Assistant. Anyone nearby with a sniffer could still see entity names, states and button presses, so choose entities with that in mind.
- The protocol is documented in [PROTOCOL.md](flipper_app/ha_remote/PROTOCOL.md).

## Development

```sh
pip install -r requirements_test.txt
pytest
```

The protocol tests compile the Flipper app's protocol code (`zr_proto.c`) with the system C compiler and run the integration's Python side against it, so they need `cc` or `gcc`.
