/*
 * Runs zr_proto.c on a PC as a stand-in Flipper, for the Home Assistant tests.
 * stdin: bytes as Home Assistant would write them. Lines starting with '#'
 * are test commands instead:
 *   #CMD <index> <action>   press a button on the entity list
 *   #DUMP                   print the state of the protocol
 *   #UNPAIR                 forget the pairing
 *   #DISCONNECT             the BLE link dropped
 *   #BOPEN <entity>         open the media browser on an entity
 *   #BENTER <item>          open an item on the current page
 *   #BPAGE <offset>         another page of the current node
 *   #BPLAY <item>           play an item
 *   #BBACK                  up one level (or close)
 *   #BDUMP                  print the browser page
 *   #BAT <percent> <0|1>    report the battery
 *   #NOTE                   print the last notification
 *   #VER <app version>      report the app version (firmware Unleashed, API 88.30)
 *   #UACCEPT / #UDECLINE    answer an update offer
 *   #UNOSD                  make opening the update file fail
 *   #UDUMP                  print the update state
 * stdout: what the Flipper would notify, plus "#..." lines answering #DUMP
 * and "#TOKEN ..." whenever the token changes.
 */
#include "../zr_proto.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static unsigned long rng_state = 12345;

/* The "SD card" for updates */
static uint8_t update_buf[256 * 1024];
static size_t update_len;
static bool update_open_ok = true;

static bool host_update_open(void* ctx, uint32_t size) {
    (void)ctx;
    (void)size;
    update_len = 0;
    return update_open_ok;
}

static bool host_update_write(void* ctx, const uint8_t* data, size_t len) {
    (void)ctx;
    if(update_len + len > sizeof(update_buf)) return false;
    memcpy(update_buf + update_len, data, len);
    update_len += len;
    return true;
}

static bool host_update_finish(void* ctx, bool ok, const char* version) {
    (void)ctx;
    uint8_t digest[ZR_SHA256_LEN];
    ZrSha256 sha;
    zr_sha256_init(&sha);
    zr_sha256_update(&sha, update_buf, update_len);
    zr_sha256_final(&sha, digest);
    char hex[ZR_SHA256_LEN * 2 + 1];
    zr_hex_encode(digest, ZR_SHA256_LEN, hex);
    printf("#UFINISH ok=%d version=%s len=%zu sha=%s\n", ok, version, update_len, hex);
    fflush(stdout);
    return true;
}

static void host_send(void* ctx, const char* line) {
    (void)ctx;
    printf("%s\n", line);
    fflush(stdout);
}

static void host_random(void* ctx, uint8_t* buf, size_t len) {
    (void)ctx;
    for(size_t i = 0; i < len; i++) {
        rng_state = rng_state * 1103515245ul + 12345ul;
        buf[i] = (uint8_t)(rng_state >> 16);
    }
}

static void host_token(void* ctx, bool paired, const uint8_t* token) {
    (void)ctx;
    if(paired) {
        char hex[ZR_TOKEN_LEN * 2 + 1];
        zr_hex_encode(token, ZR_TOKEN_LEN, hex);
        printf("#TOKEN %s\n", hex);
    } else {
        printf("#TOKEN none\n");
    }
    fflush(stdout);
}

int main(int argc, char** argv) {
    ZrProtoCallbacks cb = {
        .send = host_send,
        .random = host_random,
        .token_changed = host_token,
        .update_open = host_update_open,
        .update_write = host_update_write,
        .update_finish = host_update_finish,
        .ctx = NULL};
    ZrProto proto;
    if(argc > 2) rng_state = strtoul(argv[2], NULL, 10);
    zr_proto_init(&proto, &cb);
    if(argc > 1 && strcmp(argv[1], "-") != 0) {
        uint8_t token[ZR_TOKEN_LEN];
        if(!zr_hex_decode(argv[1], token, sizeof(token))) return 2;
        zr_proto_set_token(&proto, token);
    }
    printf("#PIN %s\n", proto.pin);
    fflush(stdout);

    char line[512];
    while(fgets(line, sizeof(line), stdin)) {
        if(line[0] == '#') {
            line[strcspn(line, "\r\n")] = '\0';
            if(strncmp(line, "#CMD ", 5) == 0) {
                unsigned idx;
                char action[16];
                if(sscanf(line + 5, "%u %15s", &idx, action) == 2) {
                    bool ok = zr_proto_command(&proto, (uint8_t)idx, action);
                    if(!ok) printf("#CMDFAIL\n");
                }
            } else if(strcmp(line, "#DUMP") == 0) {
                printf(
                    "#STATE session=%d paired=%d gen=%lu count=%u complete=%d pin=%s\n",
                    proto.session,
                    proto.paired,
                    (unsigned long)proto.generation,
                    proto.count,
                    proto.list_complete,
                    proto.pin);
                for(unsigned i = 0; i < proto.count; i++) {
                    ZrEntity* e = &proto.entities[i];
                    printf("#E %u|%s|%s|%s|%d\n", i, e->kind, e->state, e->name, e->pending);
                }
                printf("#END\n");
            } else if(strcmp(line, "#UNPAIR") == 0) {
                zr_proto_unpair(&proto);
                printf("#PIN %s\n", proto.pin);
            } else if(strcmp(line, "#DISCONNECT") == 0) {
                zr_proto_disconnected(&proto);
            } else if(strncmp(line, "#BOPEN ", 7) == 0) {
                if(!zr_proto_browse_open(&proto, (uint8_t)atoi(line + 7))) printf("#BFAIL\n");
            } else if(strncmp(line, "#BENTER ", 8) == 0) {
                if(!zr_proto_browse_enter(&proto, (uint8_t)atoi(line + 8), 0)) printf("#BFAIL\n");
            } else if(strncmp(line, "#BPAGE ", 7) == 0) {
                if(!zr_proto_browse_page(&proto, (uint32_t)atol(line + 7))) printf("#BFAIL\n");
            } else if(strncmp(line, "#BPLAY ", 7) == 0) {
                if(!zr_proto_browse_play(&proto, (uint8_t)atoi(line + 7))) printf("#BFAIL\n");
            } else if(strncmp(line, "#BAT ", 5) == 0) {
                unsigned pct, chg;
                if(sscanf(line + 5, "%u %u", &pct, &chg) == 2) {
                    if(!zr_proto_battery(&proto, (uint8_t)pct, chg)) printf("#BATFAIL\n");
                }
            } else if(strcmp(line, "#UACCEPT") == 0) {
                if(!zr_proto_update_accept(&proto)) printf("#UFAIL\n");
            } else if(strcmp(line, "#UDECLINE") == 0) {
                zr_proto_update_decline(&proto);
            } else if(strcmp(line, "#UNOSD") == 0) {
                update_open_ok = false;
            } else if(strncmp(line, "#VER ", 5) == 0) {
                if(!zr_proto_version(&proto, line + 5, "Unleashed", 88, 30)) printf("#UFAIL\n");
            } else if(strcmp(line, "#UDUMP") == 0) {
                ZrUpdate* u = &proto.update;
                printf(
                    "#USTATE state=%d version=%s size=%lu received=%lu install=%d error=%s\n",
                    u->state,
                    u->version,
                    (unsigned long)u->size,
                    (unsigned long)u->received,
                    u->install_when_ready,
                    u->error);
            } else if(strcmp(line, "#NOTE") == 0) {
                printf(
                    "#NOTE active=%d find=%d serial=%lu title=%s text=%s\n",
                    proto.note.active,
                    proto.note.find,
                    (unsigned long)proto.note.serial,
                    proto.note.title,
                    proto.note.text);
            } else if(strcmp(line, "#BBACK") == 0) {
                printf("#BBACK %d\n", zr_proto_browse_back(&proto));
            } else if(strcmp(line, "#BDUMP") == 0) {
                ZrBrowse* b = &proto.browse;
                printf(
                    "#BSTATE active=%d loading=%d node=%lu offset=%lu total=%lu count=%u depth=%u title=%s error=%s\n",
                    b->active,
                    b->loading,
                    (unsigned long)b->node,
                    (unsigned long)b->offset,
                    (unsigned long)b->total,
                    b->count,
                    b->depth,
                    b->title,
                    b->error);
                for(unsigned i = 0; i < b->count; i++) {
                    printf(
                        "#BI %u|%lu|%u|%s\n",
                        i,
                        (unsigned long)b->items[i].child,
                        b->items[i].flags,
                        b->items[i].name);
                }
                printf("#END\n");
            }
            fflush(stdout);
            continue;
        }
        // One byte at a time, so the line reassembly is exercised too
        for(size_t i = 0; line[i]; i++) {
            zr_proto_feed(&proto, (const uint8_t*)&line[i], 1);
        }
    }
    return 0;
}
