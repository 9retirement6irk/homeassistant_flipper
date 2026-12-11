# Changelog

## ESPHome ping — 2026-12-10

- New: `esphome/flipper_ping.yaml`, an ESPHome package that pairs an ESP32 with the Flipper (typing its PIN once) and sets off the Flipper's ping alert from a Home Assistant button, with no app open on the Flipper.
## HA Remote app 0.3 — 2026-12-10

- Fixed: the app never answered Home Assistant, so pairing failed with "Couldn't reach the Flipper". The firmware only reports a connection after Bluetooth pairing, which this app doesn't use, so the app now tracks the connection itself (Home Assistant subscribing to notifications or writing).

## 0.1.1 — 2026-12-10

- Fixed: the Flipper app never advertised, so Home Assistant couldn't find it. Its advertisement was 3 bytes over the 31 byte limit once the Bluetooth stack added its TX power field. The advertised name is now `HARmt`; Home Assistant shows "HA Remote on Flipper".

## 0.1.0 — 2026-12-10

- First release: the Zero Remote integration and the HA Remote Flipper app. Control Home Assistant entities from a Flipper Zero through any Bluetooth proxy, paired with a PIN, entities picked in the options.
- Moved here from homeassistant_parfumo (formerly homeassistant_integrations) so HACS can install it.
