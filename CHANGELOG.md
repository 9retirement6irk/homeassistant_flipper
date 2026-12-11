# Changelog

## 0.3.3 — 2026-12-11

- Fixed: the app's version report could be dropped when it arrived in the same instant the connection finished setting up. It was never re-sent, so the update entity stayed "unknown". Reports that arrive during setup are now held and handled.
- The update entity now recognises HA Remote 0.4 and older, which don't report a version and can't update over Bluetooth. It shows "0.4 or older", the latest release, and a note to copy 0.5 or newer once with qFlipper, instead of "unknown".


## 0.3.1 — 2026-12-11

- New: volume controls at the top of a media player's library: Volume up, Volume down, Mute/Unmute and a Set volume list (0–100%), offered as far as the player supports them. The current volume shows in the title.
- Media players in the entity list now show their volume (e.g. `play 35%`, `idle 20%`, `pause mute`). Left/Right still turn them down/up.
- Only the integration changed; the Flipper app stays at 0.5.


## 0.3.0 / HA Remote app 0.5 — 2026-12-10

- New: HA Remote updates over Bluetooth. The Flipper offers a newer build on its own screen (OK to install, Back to skip), and a **HA Remote app** update entity in Home Assistant installs it remotely with progress. Builds come from GitHub releases, which now get a `.fap` per firmware attached automatically, and Home Assistant picks the one for the Flipper's firmware.
- The transfer is checked with SHA-256. The app installs itself by restarting from a staging copy, and an update you skip is offered again the next time the app opens.


## 0.2.0 / HA Remote app 0.4 — 2026-12-10

- New: music library on the Flipper. OK on a media player opens its library from the player's media browser. With Music Assistant, that's playlists, artists, albums, tracks, radio stations, podcasts and audiobooks, plus play/pause, next and previous. OK plays, Right opens, and long lists come 20 at a time. - New: OK on a select or input select opens a list of its options (the current one marked `*`). Picking one selects it.
- New: holding OK on a light opens a menu with brightness steps, colors and white temperatures, offering only what that light supports.
- New: a **Notification** entity and a **Find Flipper** button. While HA Remote is open, the Flipper shows the message with a beep, vibration and flash until a key is pressed; Find keeps alerting for up to a minute.
- New: **Battery** and **Charging** sensors, reported by the app. The battery keeps its last value while the app is closed.
- Both need the integration and the Flipper app updated.


## 0.1.2 — 2026-12-10

- Fixed: after closing and reopening HA Remote, the Flipper stayed on "Waiting for Home Assistant". Home Assistant only reports an advertisement when it changes, and the Flipper's never does, so the integration now also checks every 5 seconds whether the Flipper was heard recently. Failed attempts are retried after 5 seconds instead of 15.


## ESPHome ping — 2026-12-10

- New: `esphome/flipper_ping.yaml`, an ESPHome package that pairs an ESP32 with the Flipper (typing its PIN once) and sets off the Flipper's ping alert from a Home Assistant button, with no app open on the Flipper.

## HA Remote app 0.3 — 2026-12-10

- Fixed: the app never answered Home Assistant, so pairing failed with "Couldn't reach the Flipper". The firmware only reports a connection after Bluetooth pairing, which this app doesn't use, so the app now tracks the connection itself (Home Assistant subscribing to notifications or writing).

## 0.1.1 — 2026-12-10

- Fixed: the Flipper app never advertised, so Home Assistant couldn't find it. Its advertisement was 3 bytes over the 31 byte limit once the Bluetooth stack added its TX power field. The advertised name is now `HARmt`; Home Assistant shows "HA Remote on Flipper".

## 0.1.0 — 2026-12-10

- First release: the Zero Remote integration and the HA Remote Flipper app. Control Home Assistant entities from a Flipper Zero through any Bluetooth proxy, paired with a PIN, entities picked in the options.
- Moved here from homeassistant_parfumo (formerly homeassistant_integrations) so HACS can install it.
