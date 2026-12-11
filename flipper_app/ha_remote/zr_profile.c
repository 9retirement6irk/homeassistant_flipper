#include "zr_profile.h"

#include <furi.h>
#include <furi_hal_version.h>
#include <furi_ble/event_dispatcher.h>
#include <furi_ble/gatt.h>

#include <string.h>

#define TAG "ZrProfile"

/* Shown in Bluetooth scans. The advertisement holds 31 bytes: the stack adds
 * Flags (3) and TX power (3) itself, the 128 bit service UUID takes 18 and the
 * name 2 + its length, so the name can be 5 characters at most. A longer one
 * makes aci_gap_set_discoverable fail and the Flipper doesn't advertise at all. */
#define ZR_ADV_NAME "HARmt"
_Static_assert(3 + 3 + 18 + 2 + sizeof(ZR_ADV_NAME) - 1 <= 31, "advertisement too long");

#define ZR_RX_LEN_MAX (64)

/* The HCI transport headers (tl.h) aren't part of the SDK, so the packet
 * layout is spelled out here; it's the same as the firmware's own services. */
#ifndef ACI_GATT_ATTRIBUTE_MODIFIED_VSEVT_CODE
#define ACI_GATT_ATTRIBUTE_MODIFIED_VSEVT_CODE (0x0C01U)
#endif

typedef struct __attribute__((packed)) {
    uint8_t type;
    uint8_t data[];
} ZrHciUartPacket;

typedef struct __attribute__((packed)) {
    uint8_t evt;
    uint8_t plen;
    uint8_t data[];
} ZrHciEventPacket;

typedef struct __attribute__((packed)) {
    uint16_t ecode;
    uint8_t data[];
} ZrBlecoreEvent;

/* 7a3e000X-5f2c-4c8b-9d1e-2b6f4a8c0e51, least significant byte first.
 * Must match const.py in the Home Assistant integration. */
#define ZR_UUID(b) \
    {0x51, 0x0e, 0x8c, 0x4a, 0x6f, 0x2b, 0x1e, 0x9d, 0x8b, 0x4c, 0x2c, 0x5f, b, 0x00, 0x3e, 0x7a}

static const uint8_t zr_service_uuid[16] = ZR_UUID(0x01);

typedef struct {
    const uint8_t* data;
    uint16_t len;
} ZrTxValue;

/* TX has a variable length value: report the maximum when the characteristic
 * is created (data == NULL), otherwise hand over the chunk being sent */
static bool zr_tx_data_callback(const void* context, const uint8_t** data, uint16_t* data_len) {
    if(data == NULL) {
        *data_len = ZR_PROFILE_CHUNK;
        return false;
    }
    const ZrTxValue* value = context;
    if(value) {
        *data = value->data;
        *data_len = value->len;
    } else {
        *data = NULL;
        *data_len = 0;
    }
    return false;
}

typedef enum {
    ZrCharRx,
    ZrCharTx,
    ZrCharCount,
} ZrChar;

static const BleGattCharacteristicParams zr_chars[ZrCharCount] = {
    [ZrCharRx] =
        {.name = "ZR RX",
         .data_prop_type = FlipperGattCharacteristicDataFixed,
         .data.fixed.length = ZR_RX_LEN_MAX,
         .uuid.Char_UUID_128 = ZR_UUID(0x02),
         .uuid_type = UUID_TYPE_128,
         .char_properties = CHAR_PROP_WRITE | CHAR_PROP_WRITE_WITHOUT_RESP,
         .security_permissions = ATTR_PERMISSION_NONE,
         .gatt_evt_mask = GATT_NOTIFY_ATTRIBUTE_WRITE,
         .is_variable = CHAR_VALUE_LEN_VARIABLE},
    [ZrCharTx] =
        {.name = "ZR TX",
         .data_prop_type = FlipperGattCharacteristicDataCallback,
         .data.callback.fn = zr_tx_data_callback,
         .data.callback.context = NULL,
         .uuid.Char_UUID_128 = ZR_UUID(0x03),
         .uuid_type = UUID_TYPE_128,
         .char_properties = CHAR_PROP_READ | CHAR_PROP_NOTIFY,
         .security_permissions = ATTR_PERMISSION_NONE,
         .gatt_evt_mask = GATT_DONT_NOTIFY_EVENTS,
         .is_variable = CHAR_VALUE_LEN_VARIABLE},
};

static const GapConfig template_config = {
    .adv_service =
        {
            .UUID_Type = UUID_TYPE_128,
            .Service_UUID_128 = ZR_UUID(0x01),
        },
    .bonding_mode = false,
    .pairing_method = GapPairingNone,
    .conn_param =
        {
            .conn_int_min = 0x18, // 30 ms
            .conn_int_max = 0x28, // 50 ms
            .slave_latency = 0,
            .supervisor_timeout = 0,
        },
};

typedef struct {
    FuriHalBleProfileBase base;
    uint16_t svc_handle;
    BleGattCharacteristicInstance chars[ZrCharCount];
    GapSvcEventHandler* event_handler;
    ZrProfileCallback callback;
    void* context;
} BleProfileZr;

static BleEventAckStatus ble_profile_zr_event_handler(void* event, void* context) {
    BleProfileZr* zr = context;
    ZrHciEventPacket* event_pckt = (ZrHciEventPacket*)((ZrHciUartPacket*)event)->data;
    if(event_pckt->evt != HCI_VENDOR_SPECIFIC_DEBUG_EVT_CODE) {
        return BleEventNotAck;
    }
    ZrBlecoreEvent* blecore_evt = (ZrBlecoreEvent*)event_pckt->data;
    if(blecore_evt->ecode != ACI_GATT_ATTRIBUTE_MODIFIED_VSEVT_CODE) {
        return BleEventNotAck;
    }

    aci_gatt_attribute_modified_event_rp0* modified =
        (aci_gatt_attribute_modified_event_rp0*)blecore_evt->data;
    // Value handle is the declaration handle + 1, the CCCD + 2
    if(modified->Attr_Handle == zr->chars[ZrCharTx].handle + 2) {
        // CCCD: bit 0 is "notifications on"
        bool on = modified->Attr_Data_Length > 0 && (modified->Attr_Data[0] & 0x01);
        if(zr->callback) {
            zr->callback(
                on ? ZrProfileEventSubscribed : ZrProfileEventUnsubscribed, NULL, 0, zr->context);
        }
        return BleEventAckFlowEnable;
    }
    if(modified->Attr_Handle != zr->chars[ZrCharRx].handle + 1) {
        return BleEventNotAck;
    }
    // Long (prepared) writes arrive in order, so the bytes can be passed on as
    // they come; the line protocol puts them back together.
    if(zr->callback && modified->Attr_Data_Length > 0) {
        zr->callback(
            ZrProfileEventData, modified->Attr_Data, modified->Attr_Data_Length, zr->context);
    }
    return BleEventAckFlowEnable;
}

static void ble_profile_zr_stop(FuriHalBleProfileBase* profile) {
    furi_check(profile);
    furi_check(profile->config == ble_profile_zr);
    BleProfileZr* zr = (BleProfileZr*)profile;

    if(zr->event_handler) {
        ble_event_dispatcher_unregister_svc_handler(zr->event_handler);
    }
    if(zr->svc_handle) {
        for(size_t i = 0; i < ZrCharCount; i++) {
            ble_gatt_characteristic_delete(zr->svc_handle, &zr->chars[i]);
        }
        ble_gatt_service_delete(zr->svc_handle);
    }
    free(zr);
}

static FuriHalBleProfileBase* ble_profile_zr_start(FuriHalBleProfileParams profile_params) {
    BleProfileZrParams* params = profile_params;
    furi_check(params);

    BleProfileZr* zr = malloc(sizeof(BleProfileZr));
    memset(zr, 0, sizeof(BleProfileZr));
    zr->base.config = ble_profile_zr;
    zr->callback = params->callback;
    zr->context = params->context;

    Service_UUID_t svc_uuid;
    memcpy(svc_uuid.Service_UUID_128, zr_service_uuid, sizeof(svc_uuid.Service_UUID_128));
    // Service declaration, declaration + value per characteristic, one CCCD
    uint8_t max_records = 1 + 2 * ZrCharCount + 1;
    if(!ble_gatt_service_add(
           UUID_TYPE_128, &svc_uuid, PRIMARY_SERVICE, max_records, &zr->svc_handle)) {
        FURI_LOG_E(TAG, "Failed to add service");
        zr->svc_handle = 0;
        free(zr);
        return NULL;
    }
    for(size_t i = 0; i < ZrCharCount; i++) {
        ble_gatt_characteristic_init(zr->svc_handle, &zr_chars[i], &zr->chars[i]);
    }

    zr->event_handler = ble_event_dispatcher_register_svc_handler(ble_profile_zr_event_handler, zr);
    return &zr->base;
}

static void ble_profile_zr_get_config(GapConfig* config, FuriHalBleProfileParams profile_params) {
    UNUSED(profile_params);
    furi_check(config);
    memcpy(config, &template_config, sizeof(GapConfig));

    // A MAC of our own, derived from the Flipper's, so it stays the same every
    // time and doesn't clash with the default or Bluetooth remote profiles
    memcpy(config->mac_address, furi_hal_version_get_ble_mac(), sizeof(config->mac_address));
    config->mac_address[2] += 3;
    config->mac_address[0] ^= 0x5a;

    // First byte of adv_name is the AD type
    memset(config->adv_name, 0, sizeof(config->adv_name));
    config->adv_name[0] = AD_TYPE_COMPLETE_LOCAL_NAME;
    memcpy(config->adv_name + 1, ZR_ADV_NAME, strlen(ZR_ADV_NAME));
}

static const FuriHalBleProfileTemplate profile_callbacks = {
    .start = ble_profile_zr_start,
    .stop = ble_profile_zr_stop,
    .get_gap_config = ble_profile_zr_get_config,
};

const FuriHalBleProfileTemplate* ble_profile_zr = &profile_callbacks;

bool ble_profile_zr_send(FuriHalBleProfileBase* profile, const uint8_t* data, size_t len) {
    furi_check(profile);
    furi_check(profile->config == ble_profile_zr);
    furi_check(len <= ZR_PROFILE_CHUNK);

    BleProfileZr* zr = (BleProfileZr*)profile;
    ZrTxValue value = {.data = data, .len = (uint16_t)len};
    // Returns true on failure
    return !ble_gatt_characteristic_update(zr->svc_handle, &zr->chars[ZrCharTx], &value);
}
