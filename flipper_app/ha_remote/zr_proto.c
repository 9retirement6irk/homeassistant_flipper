#include "zr_proto.h"
#include "zr_sha256.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define ZR_FIELDS_MAX (6)

void zr_hex_encode(const uint8_t* data, size_t len, char* out) {
    static const char digits[] = "0123456789abcdef";
    for(size_t i = 0; i < len; i++) {
        out[2 * i] = digits[data[i] >> 4];
        out[2 * i + 1] = digits[data[i] & 0x0f];
    }
    out[2 * len] = '\0';
}

static int zr_hex_value(char c) {
    if(c >= '0' && c <= '9') return c - '0';
    if(c >= 'a' && c <= 'f') return c - 'a' + 10;
    if(c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

bool zr_hex_decode(const char* hex, uint8_t* out, size_t len) {
    if(strlen(hex) != len * 2) return false;
    for(size_t i = 0; i < len; i++) {
        int hi = zr_hex_value(hex[2 * i]);
        int lo = zr_hex_value(hex[2 * i + 1]);
        if(hi < 0 || lo < 0) return false;
        out[i] = (uint8_t)((hi << 4) | lo);
    }
    return true;
}

/* HMAC-SHA256(token, role + nonce), first 16 bytes as hex. Role is 'F' when the
 * Flipper proves itself and 'H' when Home Assistant does, so one answer can't
 * be replayed as the other. */
void zr_proto_mac(const uint8_t* token, char role, const char* nonce, char* out_hex) {
    char msg[2 + ZR_NONCE_LEN * 2 + 1];
    size_t nonce_len = strlen(nonce);
    if(nonce_len > ZR_NONCE_LEN * 2) nonce_len = ZR_NONCE_LEN * 2;
    msg[0] = role;
    memcpy(msg + 1, nonce, nonce_len);
    uint8_t mac[ZR_SHA256_LEN];
    zr_hmac_sha256(token, ZR_TOKEN_LEN, (const uint8_t*)msg, 1 + nonce_len, mac);
    zr_hex_encode(mac, ZR_MAC_LEN, out_hex);
}

static bool zr_equal_const_time(const char* a, const char* b) {
    size_t la = strlen(a);
    size_t lb = strlen(b);
    unsigned diff = (unsigned)(la ^ lb);
    for(size_t i = 0; i < la && i < lb; i++) {
        diff |= (unsigned)(a[i] ^ b[i]);
    }
    return diff == 0;
}

static void zr_copy(char* dst, size_t dst_size, const char* src) {
    size_t n = strlen(src);
    if(n >= dst_size) n = dst_size - 1;
    memcpy(dst, src, n);
    dst[n] = '\0';
}

static bool zr_parse_uint(const char* s, uint32_t max, uint32_t* out) {
    if(!*s) return false;
    uint32_t v = 0;
    for(; *s; s++) {
        if(*s < '0' || *s > '9') return false;
        v = v * 10 + (uint32_t)(*s - '0');
        if(v > max) return false;
    }
    *out = v;
    return true;
}

static void zr_send(ZrProto* proto, const char* line) {
    if(proto->cb.send) proto->cb.send(proto->cb.ctx, line);
}

static void zr_new_pin(ZrProto* proto) {
    uint8_t rnd[4];
    proto->cb.random(proto->cb.ctx, rnd, sizeof(rnd));
    uint32_t v = ((uint32_t)rnd[0] << 24 | (uint32_t)rnd[1] << 16 | (uint32_t)rnd[2] << 8 |
                  rnd[3]) %
                 1000000u;
    snprintf(proto->pin, sizeof(proto->pin), "%06lu", (unsigned long)v);
    proto->pin_failures = 0;
}

static void zr_clear_list(ZrProto* proto) {
    memset(&proto->browse, 0, sizeof(proto->browse)); // indexes into the old list
    proto->count = 0;
    proto->received = 0;
    proto->list_complete = false;
    memset(proto->entities, 0, sizeof(proto->entities));
}

void zr_proto_init(ZrProto* proto, const ZrProtoCallbacks* callbacks) {
    memset(proto, 0, sizeof(ZrProto));
    proto->cb = *callbacks;
    zr_new_pin(proto);
}

void zr_proto_set_token(ZrProto* proto, const uint8_t* token) {
    if(token) {
        memcpy(proto->token, token, ZR_TOKEN_LEN);
        proto->paired = true;
    } else {
        memset(proto->token, 0, ZR_TOKEN_LEN);
        proto->paired = false;
        zr_new_pin(proto);
    }
}

void zr_proto_unpair(ZrProto* proto) {
    zr_proto_set_token(proto, NULL);
    proto->session = ZrSessionIdle;
    zr_clear_list(proto);
    if(proto->cb.token_changed) proto->cb.token_changed(proto->cb.ctx, false, NULL);
}

static void zr_update_fail(ZrProto* proto, const char* reason, bool tell) {
    ZrUpdate* u = &proto->update;
    bool was_receiving = u->state == ZrUpdateReceiving;
    u->state = ZrUpdateFailed;
    zr_copy(u->error, sizeof(u->error), reason);
    if(was_receiving && proto->cb.update_finish) {
        proto->cb.update_finish(proto->cb.ctx, false, u->version);
    }
    if(tell) {
        char out[48];
        snprintf(out, sizeof(out), "UERR|%s", reason);
        zr_send(proto, out);
    }
}

void zr_proto_disconnected(ZrProto* proto) {
    ZrUpdateState update = proto->update.state;
    if(update == ZrUpdateReceiving) {
        zr_update_fail(proto, "Connection lost", false);
    } else if(update == ZrUpdateOffered || update == ZrUpdateRequested) {
        proto->update.state = ZrUpdateIdle; // offered again on the next connection
    }
    proto->session = ZrSessionIdle;
    proto->line_len = 0;
    proto->line_overflow = false;
    zr_clear_list(proto);
}

static void zr_handle_hello(ZrProto* proto, char** f, size_t n) {
    // HELLO|<version>|<ha nonce>
    zr_clear_list(proto);
    proto->session = ZrSessionIdle;
    if(n < 3 || strcmp(f[1], ZR_PROTO_VERSION) != 0 || strlen(f[2]) != ZR_NONCE_LEN * 2) {
        zr_send(proto, "ERR|version");
        return;
    }
    uint8_t rnd[ZR_NONCE_LEN];
    proto->cb.random(proto->cb.ctx, rnd, sizeof(rnd));
    zr_hex_encode(rnd, sizeof(rnd), proto->flipper_nonce);

    char out[ZR_LINE_MAX];
    if(proto->paired) {
        char mac[ZR_MAC_LEN * 2 + 1];
        zr_proto_mac(proto->token, 'F', f[2], mac);
        snprintf(
            out, sizeof(out), "HELLO|%s|%s|%s", ZR_PROTO_VERSION, proto->flipper_nonce, mac);
        proto->session = ZrSessionHello;
    } else {
        snprintf(out, sizeof(out), "HELLO|%s|%s|UNPAIRED", ZR_PROTO_VERSION, proto->flipper_nonce);
    }
    zr_send(proto, out);
}

static void zr_handle_pair(ZrProto* proto, char** f, size_t n) {
    // PAIR|<pin>|<token hex>
    uint8_t token[ZR_TOKEN_LEN];
    if(proto->paired) {
        zr_send(proto, "PAIRFAIL|paired");
        return;
    }
    if(n < 3 || !zr_hex_decode(f[2], token, sizeof(token))) {
        zr_send(proto, "PAIRFAIL|format");
        return;
    }
    if(!zr_equal_const_time(f[1], proto->pin)) {
        proto->pin_failures++;
        if(proto->pin_failures >= ZR_PIN_TRIES) {
            zr_new_pin(proto); // a new PIN after a few wrong guesses
        }
        zr_send(proto, "PAIRFAIL|pin");
        return;
    }
    zr_proto_set_token(proto, token);
    if(proto->cb.token_changed) proto->cb.token_changed(proto->cb.ctx, true, token);
    zr_send(proto, "PAIRED");
}

static void zr_handle_auth(ZrProto* proto, char** f, size_t n) {
    // AUTH|<mac of 'H' + flipper nonce>
    if(proto->session != ZrSessionHello || n < 2) {
        zr_send(proto, "AUTHFAIL");
        return;
    }
    char expected[ZR_MAC_LEN * 2 + 1];
    zr_proto_mac(proto->token, 'H', proto->flipper_nonce, expected);
    if(!zr_equal_const_time(f[1], expected)) {
        proto->session = ZrSessionIdle;
        zr_send(proto, "AUTHFAIL");
        return;
    }
    proto->session = ZrSessionReady;
    zr_send(proto, "OK");
}

static void zr_handle_list(ZrProto* proto, char** f, size_t n) {
    // LIST|<generation>|<count>
    uint32_t gen, count;
    if(n < 3 || !zr_parse_uint(f[1], 0xffffffu, &gen) || !zr_parse_uint(f[2], 255, &count)) {
        return;
    }
    zr_clear_list(proto);
    proto->generation = gen;
    proto->count = count > ZR_MAX_ENTITIES ? ZR_MAX_ENTITIES : (uint8_t)count;
    if(proto->count == 0) proto->list_complete = true;
}

static void zr_handle_entity(ZrProto* proto, char** f, size_t n) {
    // E|<index>|<kind>|<state>|<name>
    uint32_t idx;
    if(n < 5 || !zr_parse_uint(f[1], 255, &idx) || idx >= proto->count) return;
    ZrEntity* e = &proto->entities[idx];
    zr_copy(e->kind, sizeof(e->kind), f[2]);
    zr_copy(e->state, sizeof(e->state), f[3]);
    zr_copy(e->name, sizeof(e->name), f[4]);
    e->pending = false;
    if(proto->received < proto->count) proto->received++;
}

static void zr_handle_end(ZrProto* proto, char** f, size_t n) {
    uint32_t gen;
    if(n < 2 || !zr_parse_uint(f[1], 0xffffffu, &gen) || gen != proto->generation) return;
    proto->list_complete = true;
}

static void zr_handle_state(ZrProto* proto, char** f, size_t n) {
    // S|<index>|<state>
    uint32_t idx;
    if(n < 3 || !zr_parse_uint(f[1], 255, &idx) || idx >= proto->count) return;
    ZrEntity* e = &proto->entities[idx];
    zr_copy(e->state, sizeof(e->state), f[2]);
    e->pending = false;
}

static void zr_handle_update(ZrProto* proto, const char* cmd, char** f, size_t n);

/* ---------- media browser ---------- */

static bool zr_browse_request(ZrProto* proto, uint32_t node, uint32_t offset) {
    ZrBrowse* b = &proto->browse;
    if(proto->session != ZrSessionReady) return false;
    b->node = node;
    b->offset = offset;
    b->total = 0;
    b->count = 0;
    b->received = 0;
    b->loading = true;
    b->error[0] = '\0';
    char out[64];
    snprintf(
        out,
        sizeof(out),
        "BR|%lu|%u|%lu|%lu",
        (unsigned long)proto->generation,
        b->entity,
        (unsigned long)node,
        (unsigned long)offset);
    zr_send(proto, out);
    return true;
}

bool zr_proto_browse_open(ZrProto* proto, uint8_t entity) {
    if(proto->session != ZrSessionReady || !proto->list_complete || entity >= proto->count) {
        return false;
    }
    ZrBrowse* b = &proto->browse;
    memset(b, 0, sizeof(ZrBrowse));
    b->active = true;
    b->entity = entity;
    zr_copy(b->title, sizeof(b->title), proto->entities[entity].name);
    return zr_browse_request(proto, 0, 0);
}

bool zr_proto_browse_enter(ZrProto* proto, uint8_t item, uint8_t selected_now) {
    ZrBrowse* b = &proto->browse;
    if(!b->active || b->loading || item >= b->count || !b->items[item].child) return false;
    if(b->depth >= ZR_BROWSE_DEPTH) return false;
    b->stack[b->depth++] = (ZrBrowseLevel){b->node, b->offset, selected_now};
    uint32_t child = b->items[item].child;
    b->selected = 0;
    return zr_browse_request(proto, child, 0);
}

bool zr_proto_browse_page(ZrProto* proto, uint32_t offset) {
    ZrBrowse* b = &proto->browse;
    if(!b->active || b->loading) return false;
    b->selected = 0;
    return zr_browse_request(proto, b->node, offset);
}

bool zr_proto_browse_back(ZrProto* proto) {
    ZrBrowse* b = &proto->browse;
    if(!b->active) return false;
    if(b->depth == 0) {
        b->active = false;
        return false;
    }
    ZrBrowseLevel level = b->stack[--b->depth];
    b->selected = level.selected;
    zr_browse_request(proto, level.node, level.offset);
    return true;
}

void zr_proto_browse_close(ZrProto* proto) {
    proto->browse.active = false;
}

bool zr_proto_browse_play(ZrProto* proto, uint8_t item) {
    ZrBrowse* b = &proto->browse;
    if(!b->active || b->loading || item >= b->count || proto->session != ZrSessionReady) {
        return false;
    }
    if(!(b->items[item].flags & (ZR_BROWSE_PLAYABLE | ZR_BROWSE_COMMAND))) return false;
    char out[64];
    snprintf(
        out,
        sizeof(out),
        "BP|%lu|%u|%lu|%lu",
        (unsigned long)proto->generation,
        b->entity,
        (unsigned long)b->node,
        (unsigned long)(b->offset + item));
    zr_send(proto, out);
    return true;
}

static void zr_handle_browse(ZrProto* proto, const char* cmd, char** f, size_t n) {
    ZrBrowse* b = &proto->browse;
    if(!b->active) return;
    uint32_t node, offset, total, count, idx, child;

    if(strcmp(cmd, "BL") == 0) {
        // BL|<node>|<offset>|<total>|<count>|<title>
        if(n < 6 || !zr_parse_uint(f[1], 0xffffffu, &node) ||
           !zr_parse_uint(f[2], 0xffffffu, &offset) || !zr_parse_uint(f[3], 0xffffffu, &total) ||
           !zr_parse_uint(f[4], 255, &count)) {
            return;
        }
        if(!b->loading || node != b->node || offset != b->offset) return; // an old answer
        b->total = total;
        b->count = count > ZR_BROWSE_PAGE ? ZR_BROWSE_PAGE : (uint8_t)count;
        b->received = 0;
        memset(b->items, 0, sizeof(b->items));
        if(f[5][0]) zr_copy(b->title, sizeof(b->title), f[5]);
    } else if(strcmp(cmd, "BI") == 0) {
        // BI|<index on page>|<child node>|<flags>|<name>
        if(!b->loading || n < 5 || !zr_parse_uint(f[1], 255, &idx) || idx >= b->count ||
           !zr_parse_uint(f[2], 0xffffffu, &child)) {
            return;
        }
        ZrBrowseItem* item = &b->items[idx];
        item->child = child;
        item->flags = 0;
        for(const char* c = f[3]; *c; c++) {
            if(*c == 'p') item->flags |= ZR_BROWSE_PLAYABLE;
            if(*c == 'e') item->flags |= ZR_BROWSE_EXPANDABLE;
            if(*c == 'c') item->flags |= ZR_BROWSE_COMMAND;
        }
        if(!child) item->flags &= ~ZR_BROWSE_EXPANDABLE;
        zr_copy(item->name, sizeof(item->name), f[4]);
        if(b->received < b->count) b->received++;
    } else if(strcmp(cmd, "BE") == 0) {
        // BE|<node>|<offset>
        if(!b->loading || n < 3 || !zr_parse_uint(f[1], 0xffffffu, &node) ||
           !zr_parse_uint(f[2], 0xffffffu, &offset) || node != b->node || offset != b->offset) {
            return;
        }
        b->loading = false;
        if(b->selected >= b->count) b->selected = 0;
    } else if(strcmp(cmd, "BX") == 0) {
        // BX|<node>|<offset>|<message>
        if(!b->loading || n < 4 || !zr_parse_uint(f[1], 0xffffffu, &node) ||
           !zr_parse_uint(f[2], 0xffffffu, &offset) || node != b->node || offset != b->offset) {
            return;
        }
        b->loading = false;
        b->count = 0;
        zr_copy(b->error, sizeof(b->error), f[3]);
    }
}

static void zr_handle_line(ZrProto* proto, char* line) {
    char* f[ZR_FIELDS_MAX];
    size_t n = 0;
    // Split on '|'; the last field keeps any further '|' (names can't hold one anyway)
    f[n++] = line;
    for(char* p = line; *p && n < ZR_FIELDS_MAX; p++) {
        if(*p == '|') {
            *p = '\0';
            f[n++] = p + 1;
        }
    }

    const char* cmd = f[0];
    if(strcmp(cmd, "HELLO") == 0) {
        zr_handle_hello(proto, f, n);
    } else if(strcmp(cmd, "PAIR") == 0) {
        zr_handle_pair(proto, f, n);
    } else if(strcmp(cmd, "AUTH") == 0) {
        zr_handle_auth(proto, f, n);
    } else if(proto->session != ZrSessionReady) {
        // Everything below needs an authenticated session
        return;
    } else if(strcmp(cmd, "LIST") == 0) {
        zr_handle_list(proto, f, n);
    } else if(strcmp(cmd, "E") == 0) {
        zr_handle_entity(proto, f, n);
    } else if(strcmp(cmd, "END") == 0) {
        zr_handle_end(proto, f, n);
    } else if(strcmp(cmd, "S") == 0) {
        zr_handle_state(proto, f, n);
    } else if(strcmp(cmd, "PING") == 0) {
        zr_send(proto, "PONG");
    } else if(cmd[0] == 'B') {
        zr_handle_browse(proto, cmd, f, n);
    } else if(cmd[0] == 'U') {
        zr_handle_update(proto, cmd, f, n);
    } else if(strcmp(cmd, "N") == 0) {
        // N|<flags>|<title>|<text>; flags: f = keep alerting until a key is pressed
        if(n < 4) return;
        ZrNotification* note = &proto->note;
        note->find = strchr(f[1], 'f') != NULL;
        zr_copy(note->title, sizeof(note->title), f[2]);
        zr_copy(note->text, sizeof(note->text), f[3]);
        note->active = true;
        note->serial++;
    }
}

void zr_proto_feed(ZrProto* proto, const uint8_t* data, size_t len) {
    for(size_t i = 0; i < len; i++) {
        char c = (char)data[i];
        if(c == '\r') continue;
        if(c == '\n') {
            if(!proto->line_overflow && proto->line_len > 0) {
                proto->line[proto->line_len] = '\0';
                zr_handle_line(proto, proto->line);
            }
            proto->line_len = 0;
            proto->line_overflow = false;
        } else if(proto->line_len < ZR_LINE_MAX - 1) {
            proto->line[proto->line_len++] = c;
        } else {
            proto->line_overflow = true; // drop the whole line
        }
    }
}

/* ---------- app update ---------- */

int zr_base64_decode(const char* in, uint8_t* out, size_t out_max) {
    uint32_t acc = 0;
    int bits = 0;
    size_t n = 0;
    for(; *in && *in != '='; in++) {
        char c = *in;
        int v;
        if(c >= 'A' && c <= 'Z')
            v = c - 'A';
        else if(c >= 'a' && c <= 'z')
            v = c - 'a' + 26;
        else if(c >= '0' && c <= '9')
            v = c - '0' + 52;
        else if(c == '+')
            v = 62;
        else if(c == '/')
            v = 63;
        else
            return -1;
        acc = (acc << 6) | (uint32_t)v;
        bits += 6;
        if(bits >= 8) {
            bits -= 8;
            if(n >= out_max) return -1;
            out[n++] = (uint8_t)(acc >> bits);
        }
    }
    return (int)n;
}

bool zr_proto_version(
    ZrProto* proto,
    const char* app_version,
    const char* firmware_origin,
    uint16_t api_major,
    uint16_t api_minor) {
    if(proto->session != ZrSessionReady) return false;
    char origin[24];
    zr_copy(origin, sizeof(origin), firmware_origin ? firmware_origin : "");
    for(char* c = origin; *c; c++) {
        if(*c == '|') *c = ' ';
    }
    char out[80];
    snprintf(out, sizeof(out), "VER|%s|%s|%u|%u", app_version, origin, api_major, api_minor);
    zr_send(proto, out);
    return true;
}

bool zr_proto_update_accept(ZrProto* proto) {
    ZrUpdate* u = &proto->update;
    if(u->state != ZrUpdateOffered || proto->session != ZrSessionReady) return false;
    u->state = ZrUpdateRequested;
    u->install_when_ready = true;
    char out[40];
    snprintf(out, sizeof(out), "UPGET|%s", u->version);
    zr_send(proto, out);
    return true;
}

void zr_proto_update_decline(ZrProto* proto) {
    ZrUpdate* u = &proto->update;
    if(u->state == ZrUpdateOffered) {
        zr_copy(u->declined, sizeof(u->declined), u->version);
        u->state = ZrUpdateIdle;
    } else if(u->state == ZrUpdateFailed || u->state == ZrUpdateReady) {
        u->state = ZrUpdateIdle;
    }
}

static void zr_handle_update(ZrProto* proto, const char* cmd, char** f, size_t n) {
    ZrUpdate* u = &proto->update;
    uint32_t value;

    if(strcmp(cmd, "UPD") == 0) {
        // UPD|<version>|<size>: an offer
        if(n < 3 || !zr_parse_uint(f[2], 0xffffffu, &value)) return;
        if(u->state == ZrUpdateReceiving || u->state == ZrUpdateRequested) return;
        if(strcmp(f[1], u->declined) == 0) return;
        zr_copy(u->version, sizeof(u->version), f[1]);
        u->size = value;
        u->state = ZrUpdateOffered;
    } else if(strcmp(cmd, "UB") == 0) {
        // UB|<version>|<size>|<sha256 hex>|<flags>; flag a = install when done
        if(n < 4 || !zr_parse_uint(f[2], 0xffffffu, &value) || value == 0) return;
        if(u->state == ZrUpdateReceiving) zr_update_fail(proto, "Restarted", false);
        bool requested = u->state == ZrUpdateRequested;
        memset(u, 0, sizeof(ZrUpdate));
        zr_copy(u->version, sizeof(u->version), f[1]);
        u->size = value;
        u->install_when_ready = requested || (n >= 5 && strchr(f[4], 'a') != NULL);
        if(!zr_hex_decode(f[3], u->sha256, sizeof(u->sha256))) {
            zr_update_fail(proto, "Bad checksum", true);
            return;
        }
        if(!proto->cb.update_open || !proto->cb.update_open(proto->cb.ctx, value)) {
            zr_update_fail(proto, "Can't write the SD card", true);
            return;
        }
        zr_sha256_init(&u->hash);
        u->state = ZrUpdateReceiving;
        zr_send(proto, "UACK|0");
    } else if(strcmp(cmd, "UD") == 0) {
        // UD|<offset>|<base64>
        if(u->state != ZrUpdateReceiving) return;
        if(n < 3 || !zr_parse_uint(f[1], 0xffffffu, &value) || value != u->received) {
            zr_update_fail(proto, "Out of order", true);
            return;
        }
        uint8_t data[ZR_UPDATE_CHUNK_MAX];
        int len = zr_base64_decode(f[2], data, sizeof(data));
        if(len <= 0 || u->received + (uint32_t)len > u->size) {
            zr_update_fail(proto, "Bad data", true);
            return;
        }
        if(!proto->cb.update_write(proto->cb.ctx, data, (size_t)len)) {
            zr_update_fail(proto, "Can't write the SD card", true);
            return;
        }
        zr_sha256_update(&u->hash, data, (size_t)len);
        u->received += (uint32_t)len;
        if(u->received - u->acked >= ZR_UPDATE_ACK_EVERY || u->received == u->size) {
            u->acked = u->received;
            char out[24];
            snprintf(out, sizeof(out), "UACK|%lu", (unsigned long)u->received);
            zr_send(proto, out);
        }
    } else if(strcmp(cmd, "UE") == 0) {
        if(u->state != ZrUpdateReceiving) return;
        uint8_t digest[ZR_SHA256_LEN];
        zr_sha256_final(&u->hash, digest);
        if(u->received != u->size) {
            zr_update_fail(proto, "Incomplete", true);
            return;
        }
        unsigned diff = 0;
        for(size_t i = 0; i < ZR_SHA256_LEN; i++) diff |= digest[i] ^ u->sha256[i];
        if(diff) {
            zr_update_fail(proto, "Checksum mismatch", true);
            return;
        }
        if(!proto->cb.update_finish(proto->cb.ctx, true, u->version)) {
            u->state = ZrUpdateFailed;
            zr_copy(u->error, sizeof(u->error), "Can't save it");
            zr_send(proto, "UERR|Can't save it");
            return;
        }
        u->state = ZrUpdateReady;
        char out[40];
        snprintf(out, sizeof(out), "UOK|%s", u->version);
        zr_send(proto, out);
    } else if(strcmp(cmd, "UX") == 0) {
        if(u->state == ZrUpdateReceiving) zr_update_fail(proto, "Cancelled", false);
    }
}

bool zr_proto_battery(ZrProto* proto, uint8_t percent, bool charging) {
    if(proto->session != ZrSessionReady) return false;
    char out[24];
    snprintf(out, sizeof(out), "BAT|%u|%u", percent, charging ? 1 : 0);
    zr_send(proto, out);
    return true;
}

bool zr_proto_command(ZrProto* proto, uint8_t index, const char* action) {
    if(proto->session != ZrSessionReady || !proto->list_complete || index >= proto->count) {
        return false;
    }
    char out[48];
    snprintf(out, sizeof(out), "CMD|%lu|%u|%s", (unsigned long)proto->generation, index, action);
    zr_send(proto, out);
    proto->entities[index].pending = true;
    return true;
}
