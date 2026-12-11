/**
 * HA Remote line protocol, Flipper side. Plain C with no Flipper headers so
 * it can be unit tested on a PC. See PROTOCOL.md for the messages.
 */
#pragma once

#include "zr_sha256.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define ZR_PROTO_VERSION    "1"
#define ZR_TOKEN_LEN        (16)
#define ZR_NONCE_LEN        (8)
#define ZR_MAC_LEN          (16)
#define ZR_PIN_LEN          (6)
#define ZR_PIN_TRIES        (3)
#define ZR_MAX_ENTITIES     (48)
#define ZR_NAME_MAX         (32) // including the terminator
#define ZR_STATE_MAX        (16)
#define ZR_KIND_MAX         (16)
#define ZR_LINE_MAX         (160)

/* Media browser: one page of a media player's library at a time */
#define ZR_BROWSE_PAGE       (20)
#define ZR_BROWSE_DEPTH      (8)
#define ZR_BROWSE_PLAYABLE   (1 << 0) // OK plays it
#define ZR_BROWSE_EXPANDABLE (1 << 1) // has items of its own
#define ZR_BROWSE_COMMAND    (1 << 2) // play/pause, next, previous

#define ZR_NOTE_TEXT_MAX (120)

#define ZR_VERSION_MAX     (16)
#define ZR_UPDATE_ACK_EVERY (1024) // bytes between UACKs
#define ZR_UPDATE_CHUNK_MAX (96) // bytes in one UD line

typedef enum {
    ZrSessionIdle, // no Home Assistant connected, or it hasn't said hello
    ZrSessionHello, // we answered HELLO, waiting for AUTH
    ZrSessionReady, // both sides proved they hold the token
} ZrSessionState;

typedef struct {
    char kind[ZR_KIND_MAX]; // Home Assistant domain, e.g. "light"
    char name[ZR_NAME_MAX];
    char state[ZR_STATE_MAX];
    bool pending; // a command was sent and no new state has come back yet
} ZrEntity;

typedef struct {
    char name[ZR_NAME_MAX];
    uint32_t child; // node to ask for when opening it, 0 if it can't be opened
    uint8_t flags; // ZR_BROWSE_*
} ZrBrowseItem;

typedef struct {
    uint32_t node;
    uint32_t offset;
    uint8_t selected;
} ZrBrowseLevel;

typedef struct {
    bool active;
    uint8_t entity; // index in the entity list
    bool loading;
    uint32_t node; // node 0 is the player's top level
    uint32_t offset; // first item of this page
    uint32_t total; // items in the whole node
    uint8_t count; // items on this page
    uint8_t received;
    uint8_t selected; // where the cursor goes when this page arrives
    char title[ZR_NAME_MAX];
    char error[ZR_NAME_MAX];
    ZrBrowseItem items[ZR_BROWSE_PAGE];
    ZrBrowseLevel stack[ZR_BROWSE_DEPTH];
    uint8_t depth;
} ZrBrowse;

typedef struct {
    bool active; // shown until a key is pressed
    bool find; // "find my Flipper": keep alerting
    char title[ZR_NAME_MAX];
    char text[ZR_NOTE_TEXT_MAX];
    uint32_t serial; // bumps with each new notification
} ZrNotification;

typedef enum {
    ZrUpdateIdle,
    ZrUpdateOffered, // Home Assistant has a newer version: ask
    ZrUpdateRequested, // the user said yes, waiting for it to start
    ZrUpdateReceiving,
    ZrUpdateReady, // downloaded and checked
    ZrUpdateFailed,
} ZrUpdateState;

typedef struct {
    ZrUpdateState state;
    char version[ZR_VERSION_MAX];
    uint32_t size;
    uint32_t received;
    uint32_t acked;
    uint8_t sha256[ZR_SHA256_LEN];
    ZrSha256 hash;
    bool install_when_ready; // the user already agreed, on the Flipper or in Home Assistant
    char declined[ZR_VERSION_MAX]; // "not now" for this version, this session
    char error[ZR_NAME_MAX];
} ZrUpdate;

typedef struct {
    /* Sends one message; the implementation adds the newline */
    void (*send)(void* ctx, const char* line);
    void (*random)(void* ctx, uint8_t* buf, size_t len);
    /* The pairing token changed: save it (paired) or delete it (!paired) */
    void (*token_changed)(void* ctx, bool paired, const uint8_t* token);
    /* Storing a downloaded update: open (create) the staging file, append,
     * then finish(ok): keep it if ok, delete it otherwise. Optional. */
    bool (*update_open)(void* ctx, uint32_t size);
    bool (*update_write)(void* ctx, const uint8_t* data, size_t len);
    bool (*update_finish)(void* ctx, bool ok, const char* version);
    void* ctx;
} ZrProtoCallbacks;

typedef struct {
    ZrProtoCallbacks cb;

    bool paired;
    uint8_t token[ZR_TOKEN_LEN];
    char pin[ZR_PIN_LEN + 1];
    uint8_t pin_failures;

    ZrSessionState session;
    char flipper_nonce[ZR_NONCE_LEN * 2 + 1];

    uint32_t generation;
    uint8_t count; // entities announced in LIST
    uint8_t received; // entities received so far
    bool list_complete;
    ZrEntity entities[ZR_MAX_ENTITIES];

    ZrBrowse browse;
    ZrNotification note;
    ZrUpdate update;

    char line[ZR_LINE_MAX];
    size_t line_len;
    bool line_overflow;
} ZrProto;

void zr_proto_init(ZrProto* proto, const ZrProtoCallbacks* callbacks);

/** Load a saved token (paired) or make a fresh PIN (token NULL) */
void zr_proto_set_token(ZrProto* proto, const uint8_t* token);

/** Forget the pairing and show a new PIN */
void zr_proto_unpair(ZrProto* proto);

/** Bytes written by Home Assistant, in any chunking */
void zr_proto_feed(ZrProto* proto, const uint8_t* data, size_t len);

/** The link dropped: forget the session and the entity list */
void zr_proto_disconnected(ZrProto* proto);

/** Ask Home Assistant to act on an entity: "ok", "left" or "right" */
bool zr_proto_command(ZrProto* proto, uint8_t index, const char* action);

/** Media browser. All return false if nothing was sent. */
bool zr_proto_browse_open(ZrProto* proto, uint8_t entity);
bool zr_proto_browse_enter(ZrProto* proto, uint8_t item, uint8_t selected_now);
bool zr_proto_browse_page(ZrProto* proto, uint32_t offset);
bool zr_proto_browse_play(ZrProto* proto, uint8_t item);
/** Up one level; returns false when the browser closed instead */
bool zr_proto_browse_back(ZrProto* proto);
void zr_proto_browse_close(ZrProto* proto);

/** Tell Home Assistant which app and firmware this is (ready session only) */
bool zr_proto_version(
    ZrProto* proto,
    const char* app_version,
    const char* firmware_origin,
    uint16_t api_major,
    uint16_t api_minor);

/** The user said yes (OK) or not now (Back) to an offered update */
bool zr_proto_update_accept(ZrProto* proto);
void zr_proto_update_decline(ZrProto* proto);

/** Decode base64 into out; returns the length, or -1 */
int zr_base64_decode(const char* in, uint8_t* out, size_t out_max);

/** Report the battery (only sent in a ready session) */
bool zr_proto_battery(ZrProto* proto, uint8_t percent, bool charging);

/** Helpers, exposed for tests */
void zr_hex_encode(const uint8_t* data, size_t len, char* out);
bool zr_hex_decode(const char* hex, uint8_t* out, size_t len);
void zr_proto_mac(const uint8_t* token, char role, const char* nonce, char* out_hex);
