/**
 * BLE profile for HA Remote: one service with an RX characteristic that Home
 * Assistant writes to and a TX characteristic the Flipper notifies on.
 * No BLE pairing: Bluetooth proxies can't enter a passkey, so the app checks a
 * shared token itself (see zr_proto.c).
 */
#pragma once

#include <furi_ble/profile_interface.h>

#include <stddef.h>
#include <stdint.h>

/* Bytes per notification; fits the default 23 byte ATT MTU */
#define ZR_PROFILE_CHUNK (20)

typedef enum {
    ZrProfileEventData, // Home Assistant wrote bytes to RX
    ZrProfileEventSubscribed, // Home Assistant switched TX notifications on
    ZrProfileEventUnsubscribed, // ... or off
} ZrProfileEvent;

/* Called from the BLE thread: copy what you need and return.
 * The firmware reports a connection (BtStatusConnected) only after BLE pairing,
 * which this profile doesn't do, so these events are how the app knows Home
 * Assistant is there. */
typedef void (*ZrProfileCallback)(
    ZrProfileEvent event,
    const uint8_t* data,
    size_t len,
    void* context);

typedef struct {
    ZrProfileCallback callback;
    void* context;
} BleProfileZrParams;

extern const FuriHalBleProfileTemplate* ble_profile_zr;

/** Notify up to ZR_PROFILE_CHUNK bytes on TX */
bool ble_profile_zr_send(FuriHalBleProfileBase* profile, const uint8_t* data, size_t len);
