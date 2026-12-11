# Zero Remote — control Home Assistant from a Flipper Zero

Zero Remote turns a Flipper Zero into a remote for Home Assistant over Bluetooth. It has two parts:

- **HA Remote**, the Flipper app ([`flipper_app/ha_remote`](flipper_app/ha_remote)). It advertises while it's open and lists your entities with their live state.
- **Zero Remote**, the Home Assistant integration ([`custom_components/zero_remote`](custom_components/zero_remote)). It connects to the Flipper through whichever adapter or [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html) hears it best, sends the entities you picked, and carries out the buttons you press.

| Flipper button | Does |
|---|---|
| Up / Down | move through the list |
| OK | toggle, run a scene or script, press a button, play/pause, lock/unlock |
| Right / Left | brighter/dimmer, open/close, warmer/cooler, louder/quieter, next/previous option |
| OK on a media player | open its library (see below) |
| OK on a select or input select | pick from its options (the current one is marked `*`) |
| Hold OK on a light | brightness steps, colors and white temperatures (whatever the light supports) |
| Hold OK (waiting screen) | unpair |

The Flipper can also show sensors and binary sensors, read-only.

**Music.** OK on a media player opens its library, read from the player's own media browser. A Music Assistant player lists Playlists, Artists, Albums, Tracks, Radio stations, Podcasts and Audiobooks. Play / pause, Next and Previous sit at the top, followed by **Volume up**, **Volume down**, **Mute** and a **Set volume** list (0–100% in steps of 10), as far as the player supports them. The title shows the current volume.

| In the library | Does |
|---|---|
| Up / Down | move |
| OK | play it, or open a folder |
| Right | open it (marked `>`), e.g. an artist's albums or an album's tracks |
| Left / Back | up one level; from the top, back to the entity list |

**Notifications, find and battery.** While HA Remote is open:

- The **Notification** entity (`notify.send_message`) pops a message up on the Flipper with a beep, vibration and flash. It stays until you press a key.
- The **Find Flipper** button keeps it alerting every few seconds for up to a minute.
- **Battery** and **Charging** show its charge. The battery keeps its last value while the app is closed.
- Sending a notification while the app is closed fails with a clear error rather than getting lost. For a ping that works with no app open, see the ESPHome section below.

Long lists come 20 at a time, with **More** and **< Previous** rows. In the entity list, a media player shows its state and volume (e.g. `play 35%`), and Left and Right turn it down and up.

## Install

**Home Assistant (HACS)**

1. In HACS, open the ⋮ menu, choose **Custom repositories**, and add `https://github.com/9retirement6irk/homeassistant_flipper` as type **Integration**.
2. Download **Zero Remote**, then restart Home Assistant.

Without HACS, copy `custom_components/zero_remote` into `config/custom_components` and restart.

**Flipper**

1. Open the latest successful run of **HA Remote: build the Flipper app** under this repo's **Actions** tab.
2. Download the `.fap` that matches your firmware (official or Unleashed, release or dev).
3. Copy it to `apps/Bluetooth` on the SD card. To build it yourself, see [the app's README](flipper_app/ha_remote/README.md).

## Updating the Flipper app

Once HA Remote is installed, updates can arrive over Bluetooth. You don't need qFlipper again unless the app stops starting.

- When Home Assistant knows of a newer build for your firmware, the Flipper says so when HA Remote connects. **OK** downloads and installs it, and **Back** skips it until next time.
- The **HA Remote app** update entity in Home Assistant shows the installed and latest versions. **Install** sends the update from there, with progress, and the Flipper installs it on its own.
- Installing restarts the app: the new version starts from a staging folder, copies itself over the old one, and says "Updated". A download you skipped stays on the SD card and is offered again the next time the app opens.
- New builds come from this repo's GitHub releases. Publishing a release attaches a `.fap` for official and Unleashed firmware (release and dev). Home Assistant picks the one that matches the Flipper's firmware and checks for new ones every 6 hours. If there's no build for your firmware (after a firmware update, say), it says so instead.
- A transfer takes a minute or two through a proxy. The Flipper checks the file's SHA-256 before using it, and only Home Assistant (after the pairing token check) can send one.

## Set up

1. Open **HA Remote** on the Flipper (Apps → Bluetooth). It shows a PIN.
2. Home Assistant discovers it. You can also go to Settings → Devices & services → **Add integration** → **Zero Remote**. Enter the PIN, then pick the entities to list.
3. Change the entities later under **Configure**. A connected Flipper updates right away.

## Ping the Flipper without an app (ESPHome)

[`esphome/flipper_ping.yaml`](esphome/flipper_ping.yaml) is an ESPHome package that makes the Flipper beep, vibrate and flash, the same alert as the phone app's ping. Nothing needs to be open on the Flipper.

Bluetooth proxies can't do this. The Flipper's built-in remote-control service only accepts pairing where you type the PIN it shows, and proxies have no way to type one. ESPHome's BLE client can, so this package pairs one ESP32 with the Flipper and then connects for a moment for each ping.

1. Add the package to an ESP32 (esp-idf framework). A spare board is best. It also works on a proxy, which pauses scanning for a few seconds per ping.

   ```yaml
   substitutions:
     flipper_mac: "80:E1:26:43:58:57"   # your Flipper's normal Bluetooth address
   packages:
     flipper_ping: !include flipper_ping.yaml
   ```

   The address is the Flipper's normal one, not the one HA Remote advertises. It shows in the phone app's device info, or in a Bluetooth scanner as `Flipper <name>`.
2. Turn Bluetooth on on the Flipper (Settings → Bluetooth), disconnect the phone app, and press **Flipper pair** in Home Assistant. When the Flipper shows a PIN, type it into **Flipper PIN**. **Flipper status** says when it's paired.
3. From then on, **Flipper ping** (or an automation that presses it) sets off the alert.

**Several ESP32s:** you can put the package on several boards and pair each one with the Flipper. Don't press their ping buttons yourself, or every board that reaches the Flipper sets off its own alert. Use [`esphome/ping_flipper_script.yaml`](esphome/ping_flipper_script.yaml) as a Home Assistant script instead and call `script.ping_flipper` from automations. It pings through the board with the strongest **Flipper signal**. If that board can't get through, it tries the next one, and it stops as soon as one succeeds, so the Flipper alerts once.

Limits:

- It works within range of the paired ESP32s.
- The Flipper takes one connection at a time, so pings fail while the phone app is connected.
- HA Remote and other Bluetooth apps use a different address while they're open, so the ping can't reach the Flipper then.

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
