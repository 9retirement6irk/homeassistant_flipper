/**
 * HA Remote line protocol, Flipper side. Plain C with no Flipper headers so
 * it can be unit tested on a PC. See PROTOCOL.md for the messages.
 */
#pragma once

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
    /* Sends one message; the implementation adds the newline */
    void (*send)(void* ctx, const char* line);
    void (*random)(void* ctx, uint8_t* buf, size_t len);
    /* The pairing token changed: save it (paired) or delete it (!paired) */
    void (*token_changed)(void* ctx, bool paired, const uint8_t* token);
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

/** Helpers, exposed for tests */
void zr_hex_encode(const uint8_t* data, size_t len, char* out);
bool zr_hex_decode(const char* hex, uint8_t* out, size_t len);
void zr_proto_mac(const uint8_t* token, char role, const char* nonce, char* out_hex);
