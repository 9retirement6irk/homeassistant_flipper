# HA Remote — Flipper app

This app turns the Flipper Zero into a remote for Home Assistant. It advertises over Bluetooth LE while it's open. The [Zero Remote integration](../../custom_components/zero_remote) connects to it through whichever adapter or Bluetooth proxy hears it best. The integration then sends the entities you picked, and the Flipper lists them with their live state.

| Button | In the list |
|---|---|
| Up / Down | move |
| OK | toggle, run, press, lock/unlock; on a media player, open its library; on a select, pick an option |
| Right / Left | brighter/dimmer, open/close, warmer/cooler, louder/quieter, next/previous option |
| Hold OK on a light | brightness, color and white menu |
| Any key on a notification | dismiss it |
| Back | exit |
| Hold OK (waiting screen) | unpair |

## Build

It builds against official firmware 1.5.x and Unleashed. A `.fap` only runs on the firmware (and API version) it was built for, so use the build that matches yours.

```sh
pip install ufbt
ufbt update                      # official release SDK; for Momentum/Unleashed point --index-url at their SDK
cd flipper_app/ha_remote
ufbt                             # dist/ha_remote.fap
ufbt launch                      # build, install and start it over USB
```

The `HA Remote: build the Flipper app` GitHub Action also builds it for official and Unleashed firmware, release and dev. You can download the `.fap` from the run's artifacts and copy it to `apps/Bluetooth` on the SD card with qFlipper.

## Updates

After the first install, updates come over Bluetooth from Home Assistant: the app offers them on screen, or the Zero Remote integration's update entity sends one. Publish a GitHub release and the workflow attaches the builds Home Assistant looks for (`ha_remote-<version>-<firmware>-api<major>.<minor>.fap`).

## Notes

- Flipper apps can't run in the background, so the connection lasts as long as the app is open. Opening the app takes over Bluetooth, so the phone app disconnects until you exit.
- The app uses its own Bluetooth address, derived from the Flipper's, so Home Assistant sees the same device every time.
- The pairing token is saved in `apps_data/ha_remote/pairing.txt`.
- The protocol is in [PROTOCOL.md](PROTOCOL.md). `zr_proto.c` has no Flipper dependencies. The integration's tests compile it on a PC (`tests/host_flipper.c`) and run the Python side against it.
