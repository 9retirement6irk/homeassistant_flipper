# HA Remote / Zero Remote protocol (version 1)

The Flipper is a BLE peripheral with one service. Home Assistant connects to it as a central, usually through an ESPHome Bluetooth proxy.

| | UUID | |
|---|---|---|
| Service | `7a3e0001-5f2c-4c8b-9d1e-2b6f4a8c0e51` | advertised, with the name `HARmt` (the 31 byte advertisement has no room for more) |
| RX | `7a3e0002-5f2c-4c8b-9d1e-2b6f4a8c0e51` | write, write without response; Home Assistant → Flipper |
| TX | `7a3e0003-5f2c-4c8b-9d1e-2b6f4a8c0e51` | notify; Flipper → Home Assistant |

There's no BLE pairing or encryption, because a proxy can't type a passkey. Instead, both sides prove they hold a shared 16-byte token (below). Anyone in radio range can still read the traffic: entity names, states and button presses, plus the token at the moment of pairing.

## Framing

Messages are ASCII lines ending in `\n`, with fields separated by `|`, and are at most 159 bytes long. Writes and notifications can split a line anywhere. Home Assistant writes at most `MTU - 3` bytes at a time (20 to 64). The Flipper notifies 20 bytes at a time. Names and states never contain `|` or a newline, and Home Assistant cuts them to 31 and 15 characters.

## Pairing

The Flipper app shows a random 6-digit PIN while it isn't paired.

```
HA → HELLO|1|<ha nonce, 16 hex>
F  → HELLO|1|<flipper nonce>|UNPAIRED
HA → PAIR|<pin>|<token, 32 hex>
F  → PAIRED                       (saves the token)
F  → PAIRFAIL|pin | paired | format
```

After 3 wrong PINs, the Flipper picks a new one. A paired Flipper answers `PAIRFAIL|paired` until you hold OK on its waiting screen to unpair it.

## Connecting

```
HA → HELLO|1|<ha nonce>
F  → HELLO|1|<flipper nonce>|<mac('F', ha nonce)>
HA → AUTH|<mac('H', flipper nonce)>
F  → OK | AUTHFAIL
```

`mac(role, nonce)` is the first 16 bytes of HMAC-SHA256(token, role + nonce), as hex. Both sides pick a fresh nonce on every connection. The Flipper ignores everything below until `OK`.

## Entities

```
HA → LIST|<generation>|<count>
HA → E|<index>|<domain>|<state>|<name>     (count times)
HA → END|<generation>
HA → S|<index>|<state>                     (whenever a state changes)
F  → CMD|<generation>|<index>|ok | left | right
HA → PING      F → PONG
```

The Flipper shows at most 48 entities.

## Battery and notifications

```
F  → BAT|<percent>|<1 if charging, else 0>      after OK, on a change, and once a minute
HA → N|<flags>|<title>|<text>                    shown until a key is pressed; flag f = keep alerting
```

## Media browser

Pressing OK on a media player opens its library. Home Assistant reads it from the player's own media browser, the one the Media panel shows. For a Music Assistant player, that means Artists, Albums, Tracks, Playlists, Radio stations, Podcasts and Audiobooks. The top level also has play/pause, next and previous.

```
F  → BR|<generation>|<entity index>|<node>|<offset>    open a page; node 0 is the player's top level
HA → BL|<node>|<offset>|<total>|<count>|<title>
HA → BI|<index on page>|<child node>|<flags>|<name>    (count times)
HA → BE|<node>|<offset>
HA → BX|<node>|<offset>|<message>                     instead, when it can't be opened
F  → BP|<generation>|<entity index>|<node>|<position>  play item number <position> of <node>
```

A light opens the same way, when OK is held, as a menu: toggle, brightness steps, then `Color` and `White` folders if the light supports them.

A select or input_select opens the same way, as its options: each is playable, the current one starts with `* `, and playing one selects it. The Flipper then goes back to the entity list.

Pages hold up to 20 items. Flags are any of `p` (playable), `e` (opens: its child node is non-zero) and `c` (a play/pause, next or previous control). Node numbers are handed out by Home Assistant when a page is sent and are valid for the connection. The Flipper ignores a `BL`, `BE` or `BX` that names a node or offset other than the one it asked for last. Home Assistant sends a new list with a new generation whenever the chosen entities change, and it ignores a `CMD` that names an older generation. After every `CMD`, Home Assistant sends an `S` for that entity, even if nothing changed. That clears the "..." the Flipper shows while it waits.
