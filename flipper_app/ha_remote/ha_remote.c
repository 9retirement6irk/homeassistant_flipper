/**
 * HA Remote: control Home Assistant entities from the Flipper over BLE.
 * Home Assistant connects to the Flipper through any Bluetooth proxy, pushes
 * the entities picked in the integration's options, and acts on the buttons
 * pressed here.
 */
#include "zr_profile.h"
#include "zr_proto.h"
#include "zr_version.h"

#include <furi.h>
#include <furi_hal_bt.h>
#include <furi_hal_power.h>
#include <furi_hal_random.h>
#include <bt/bt_service/bt.h>
#include <furi_hal_info.h>
#include <furi_hal_version.h>
#include <loader/loader.h>
#include <gui/gui.h>
#include <gui/elements.h>
#include <notification/notification_messages.h>
#include <storage/storage.h>

#include <string.h>

#define TAG "HARemote"

#define ZR_DATA_DIR   STORAGE_APP_DATA_PATH_PREFIX
#define ZR_TOKEN_PATH APP_DATA_PATH("pairing.txt")
#define ZR_KEYS_PATH  APP_DATA_PATH(".bt.keys")

#define ZR_ROWS       (5)
#define ZR_ROW_HEIGHT (10)
#define ZR_LIST_TOP   (13)

#define ZR_RX_BUFFER (1024)

/* Updates are staged here with full paths, not /data: the loader starts the
 * staged copy as a different app. */
#define ZR_UPDATE_DIR      EXT_PATH("apps_data/ha_remote")
#define ZR_UPDATE_PART     ZR_UPDATE_DIR "/update.part"
#define ZR_UPDATE_FAP      ZR_UPDATE_DIR "/update.fap" // what gets started to install
#define ZR_UPDATE_BIN      ZR_UPDATE_DIR "/update.bin" // the copy it installs from
#define ZR_UPDATE_VERSION  ZR_UPDATE_DIR "/update.txt"
#define ZR_DEFAULT_PATH    EXT_PATH("apps/Bluetooth/ha_remote.fap")
#define ZR_INSTALL_ARG     "install:"

#define ZR_BATTERY_EVERY_MS (60 * 1000)
#define ZR_FIND_EVERY_MS    (3 * 1000)
#define ZR_FIND_FOR_MS      (60 * 1000)

typedef enum {
    ZrEventTypeInput,
    ZrEventTypeRx,
    ZrEventTypeLinkUp,
    ZrEventTypeLinkDown,
    ZrEventTypeBtStatus,
} ZrEventType;

typedef struct {
    ZrEventType type;
    union {
        InputEvent input;
        BtStatus bt_status;
    };
} ZrEvent;

typedef struct {
    Gui* gui;
    ViewPort* view_port;
    FuriMessageQueue* queue;
    FuriMutex* mutex; // guards proto and the selection, read by the draw callback
    NotificationApp* notifications;
    Storage* storage;

    Bt* bt;
    /* Home Assistant is connected. Tracked here because the firmware only
     * reports BtStatusConnected after BLE pairing, which this app doesn't use. */
    bool link_up;
    FuriHalBleProfileBase* profile;
    BleProfileZrParams profile_params;
    FuriStreamBuffer* rx;

    ZrProto proto;
    uint8_t selected;
    uint8_t top;
    uint8_t browse_top; // first row shown in the media browser

    uint32_t battery_sent_at; // tick; 0 = not sent in this session
    uint8_t battery_pct;
    bool battery_charging;
    uint32_t note_serial; // last notification alerted for
    uint32_t note_started_at;
    uint32_t note_alert_at; // last alert sound

    bool version_sent; // this session
    File* update_file;
    bool exit_to_install;
} ZrApp;

/* ---------- pairing token on the SD card ---------- */

static void zr_token_save(ZrApp* app, bool paired, const uint8_t* token) {
    if(!paired) {
        storage_simply_remove(app->storage, ZR_TOKEN_PATH);
        return;
    }
    storage_simply_mkdir(app->storage, ZR_DATA_DIR);
    File* file = storage_file_alloc(app->storage);
    if(storage_file_open(file, ZR_TOKEN_PATH, FSAM_WRITE, FSOM_CREATE_ALWAYS)) {
        char hex[ZR_TOKEN_LEN * 2 + 1];
        zr_hex_encode(token, ZR_TOKEN_LEN, hex);
        storage_file_write(file, hex, ZR_TOKEN_LEN * 2);
    } else {
        FURI_LOG_E(TAG, "Can't save pairing");
    }
    storage_file_close(file);
    storage_file_free(file);
}

static bool zr_token_load(ZrApp* app, uint8_t* token) {
    bool ok = false;
    File* file = storage_file_alloc(app->storage);
    if(storage_file_open(file, ZR_TOKEN_PATH, FSAM_READ, FSOM_OPEN_EXISTING)) {
        char hex[ZR_TOKEN_LEN * 2 + 1] = {0};
        if(storage_file_read(file, hex, ZR_TOKEN_LEN * 2) == ZR_TOKEN_LEN * 2) {
            ok = zr_hex_decode(hex, token, ZR_TOKEN_LEN);
        }
    }
    storage_file_close(file);
    storage_file_free(file);
    return ok;
}

/* ---------- app update: staging and installing ---------- */

static bool zr_update_open(void* ctx, uint32_t size) {
    UNUSED(size);
    ZrApp* app = ctx;
    storage_simply_mkdir(app->storage, ZR_UPDATE_DIR);
    if(app->update_file) {
        storage_file_close(app->update_file);
    } else {
        app->update_file = storage_file_alloc(app->storage);
    }
    return storage_file_open(app->update_file, ZR_UPDATE_PART, FSAM_WRITE, FSOM_CREATE_ALWAYS);
}

static bool zr_update_write(void* ctx, const uint8_t* data, size_t len) {
    ZrApp* app = ctx;
    return app->update_file && storage_file_write(app->update_file, data, len) == len;
}

static bool zr_update_finish(void* ctx, bool ok, const char* version) {
    ZrApp* app = ctx;
    if(app->update_file) {
        storage_file_close(app->update_file);
        storage_file_free(app->update_file);
        app->update_file = NULL;
    }
    if(!ok) {
        storage_simply_remove(app->storage, ZR_UPDATE_PART);
        return false;
    }
    storage_simply_remove(app->storage, ZR_UPDATE_FAP);
    if(storage_common_rename(app->storage, ZR_UPDATE_PART, ZR_UPDATE_FAP) != FSE_OK) return false;
    File* file = storage_file_alloc(app->storage);
    bool saved = storage_file_open(file, ZR_UPDATE_VERSION, FSAM_WRITE, FSOM_CREATE_ALWAYS) &&
                 storage_file_write(file, version, strlen(version)) == strlen(version);
    storage_file_close(file);
    storage_file_free(file);
    return saved;
}

/* Start the downloaded version, which installs itself over this one once this
 * app has exited (a running app's file stays open, so it can't be replaced). */
static bool zr_install_update(ZrApp* app) {
    storage_simply_remove(app->storage, ZR_UPDATE_BIN);
    if(storage_common_copy(app->storage, ZR_UPDATE_FAP, ZR_UPDATE_BIN) != FSE_OK) {
        FURI_LOG_E(TAG, "Can't copy the update");
        return false;
    }
    Loader* loader = furi_record_open(RECORD_LOADER);
    FuriString* path = furi_string_alloc();
    if(!loader_get_application_launch_path(loader, path) || furi_string_empty(path) ||
       furi_string_search_str(path, "update.fap") != FURI_STRING_FAILURE) {
        furi_string_set(path, ZR_DEFAULT_PATH);
    }
    FuriString* args = furi_string_alloc_printf(ZR_INSTALL_ARG "%s", furi_string_get_cstr(path));
    loader_enqueue_launch(
        loader, ZR_UPDATE_FAP, furi_string_get_cstr(args), LoaderDeferredLaunchFlagGui);
    furi_string_free(args);
    furi_string_free(path);
    furi_record_close(RECORD_LOADER);
    return true;
}

static bool zr_read_staged_version(ZrApp* app, char* out, size_t out_size) {
    bool ok = false;
    File* file = storage_file_alloc(app->storage);
    if(storage_file_open(file, ZR_UPDATE_VERSION, FSAM_READ, FSOM_OPEN_EXISTING)) {
        size_t n = storage_file_read(file, out, out_size - 1);
        out[n] = '\0';
        ok = n > 0;
    }
    storage_file_close(file);
    storage_file_free(file);
    return ok;
}

/* Run at start: finish an install, or offer a staged update again */
static void zr_update_startup(ZrApp* app, const char* args) {
    ZrNotification* note = &app->proto.note;
    if(args && strncmp(args, ZR_INSTALL_ARG, strlen(ZR_INSTALL_ARG)) == 0) {
        // This is the new version, started from the staging folder
        const char* target = args + strlen(ZR_INSTALL_ARG);
        storage_simply_remove(app->storage, target);
        bool ok = storage_common_copy(app->storage, ZR_UPDATE_BIN, target) == FSE_OK;
        if(ok) {
            storage_simply_remove(app->storage, ZR_UPDATE_BIN);
            storage_simply_remove(app->storage, ZR_UPDATE_VERSION);
        }
        strlcpy(note->title, ok ? "Updated" : "Update failed", sizeof(note->title));
        snprintf(
            note->text,
            sizeof(note->text),
            ok ? "HA Remote %s is installed." : "Couldn't install %s. Copy it with qFlipper.",
            ZR_APP_VERSION);
        note->active = true;
        note->serial++;
        return;
    }

    char staged[ZR_VERSION_MAX];
    bool have = storage_file_exists(app->storage, ZR_UPDATE_FAP) &&
                zr_read_staged_version(app, staged, sizeof(staged));
    if(have && strcmp(staged, ZR_APP_VERSION) != 0) {
        // Downloaded earlier but not installed: offer it again
        ZrUpdate* u = &app->proto.update;
        strlcpy(u->version, staged, sizeof(u->version));
        u->state = ZrUpdateReady;
        u->install_when_ready = false;
    } else {
        // Nothing staged, or it's this version: tidy up
        storage_simply_remove(app->storage, ZR_UPDATE_FAP);
        storage_simply_remove(app->storage, ZR_UPDATE_VERSION);
        storage_simply_remove(app->storage, ZR_UPDATE_BIN);
    }
}

/* ---------- protocol callbacks (main thread, mutex held) ---------- */

static void zr_proto_send(void* ctx, const char* line) {
    ZrApp* app = ctx;
    if(!app->profile || !app->link_up) return;

    size_t len = strlen(line);
    size_t sent = 0;
    // The line and its newline, in notification-sized pieces
    while(sent <= len) {
        uint8_t chunk[ZR_PROFILE_CHUNK];
        size_t n = 0;
        while(n < sizeof(chunk) && sent <= len) {
            chunk[n++] = sent < len ? (uint8_t)line[sent] : '\n';
            sent++;
        }
        if(!ble_profile_zr_send(app->profile, chunk, n)) {
            FURI_LOG_W(TAG, "Notify failed");
            return;
        }
    }
}

static void zr_proto_random(void* ctx, uint8_t* buf, size_t len) {
    UNUSED(ctx);
    furi_hal_random_fill_buf(buf, len);
}

static void zr_proto_token_changed(void* ctx, bool paired, const uint8_t* token) {
    ZrApp* app = ctx;
    zr_token_save(app, paired, token);
    if(paired) notification_message(app->notifications, &sequence_success);
}

/* ---------- BLE callbacks (BLE thread: hand over and return) ---------- */

static void zr_profile_callback(ZrProfileEvent type, const uint8_t* data, size_t len, void* context) {
    ZrApp* app = context;
    ZrEvent event;
    if(type == ZrProfileEventData) {
        size_t sent = furi_stream_buffer_send(app->rx, data, len, 0);
        if(sent < len) FURI_LOG_W(TAG, "RX buffer full, dropped %u bytes", len - sent);
        event.type = ZrEventTypeRx;
    } else {
        event.type = type == ZrProfileEventSubscribed ? ZrEventTypeLinkUp : ZrEventTypeLinkDown;
    }
    furi_message_queue_put(app->queue, &event, 0);
}

static void zr_bt_status_callback(BtStatus status, void* context) {
    ZrApp* app = context;
    ZrEvent event = {.type = ZrEventTypeBtStatus, .bt_status = status};
    furi_message_queue_put(app->queue, &event, 0);
}

/* ---------- drawing ---------- */

static void zr_draw_fit(Canvas* canvas, int x, int y, const char* text, int max_width) {
    char buf[ZR_NAME_MAX + 4];
    strlcpy(buf, text, sizeof(buf));
    size_t len = strlen(buf);
    if(canvas_string_width(canvas, buf) <= max_width) {
        canvas_draw_str(canvas, x, y, buf);
        return;
    }
    while(len > 0) {
        len--;
        buf[len] = '\0';
        char shown[sizeof(buf) + 2];
        snprintf(shown, sizeof(shown), "%s..", buf);
        if(canvas_string_width(canvas, shown) <= max_width) {
            canvas_draw_str(canvas, x, y, shown);
            return;
        }
    }
}

static void zr_draw_header(Canvas* canvas, const char* status) {
    canvas_set_font(canvas, FontPrimary);
    canvas_draw_str(canvas, 2, 9, "HA Remote");
    canvas_set_font(canvas, FontSecondary);
    canvas_draw_str_aligned(canvas, 126, 1, AlignRight, AlignTop, status);
    canvas_draw_line(canvas, 0, 11, 127, 11);
}

static void zr_draw_list(Canvas* canvas, ZrApp* app) {
    ZrProto* proto = &app->proto;
    canvas_set_font(canvas, FontSecondary);
    for(uint8_t row = 0; row < ZR_ROWS; row++) {
        uint8_t idx = app->top + row;
        if(idx >= proto->count) break;
        const ZrEntity* e = &proto->entities[idx];
        int y = ZR_LIST_TOP + row * ZR_ROW_HEIGHT;

        if(idx == app->selected) {
            canvas_set_color(canvas, ColorBlack);
            canvas_draw_box(canvas, 0, y, 123, ZR_ROW_HEIGHT);
            canvas_set_color(canvas, ColorWhite);
        }
        const char* state = e->pending ? "..." : e->state;
        int state_width = canvas_string_width(canvas, state);
        canvas_draw_str_aligned(canvas, 121, y + 1, AlignRight, AlignTop, state);
        zr_draw_fit(canvas, 2, y + 8, e->name[0] ? e->name : "?", 117 - state_width);
        canvas_set_color(canvas, ColorBlack);
    }
    if(proto->count > ZR_ROWS) {
        elements_scrollbar_pos(canvas, 127, ZR_LIST_TOP, 64 - ZR_LIST_TOP, app->selected, proto->count);
    }
}

/* ---------- media browser (also a select's options) ---------- */

static bool zr_is_select(const char* kind) {
    return strcmp(kind, "select") == 0 || strcmp(kind, "input_select") == 0;
}

/* Rows on a browser page: "< Previous" unless it's the first page, the items,
 * then "More" if the node has more */
typedef enum {
    ZrRowPrevious,
    ZrRowItem,
    ZrRowMore,
} ZrRowType;

static uint8_t zr_browse_rows(const ZrBrowse* b) {
    bool prev = b->offset > 0;
    bool more = b->offset + b->count < b->total;
    return b->count + (prev ? 1 : 0) + (more ? 1 : 0);
}

static ZrRowType zr_browse_row(const ZrBrowse* b, uint8_t row, uint8_t* item) {
    if(b->offset > 0) {
        if(row == 0) return ZrRowPrevious;
        row--;
    }
    if(row < b->count) {
        *item = row;
        return ZrRowItem;
    }
    return ZrRowMore;
}

static void zr_draw_browser(Canvas* canvas, ZrApp* app) {
    ZrBrowse* b = &app->proto.browse;
    canvas_set_font(canvas, FontPrimary);
    zr_draw_fit(canvas, 2, 9, b->title, b->loading ? 108 : 124);
    if(b->loading) {
        canvas_set_font(canvas, FontSecondary);
        canvas_draw_str_aligned(canvas, 126, 1, AlignRight, AlignTop, "...");
    }
    canvas_draw_line(canvas, 0, 11, 127, 11);
    canvas_set_font(canvas, FontSecondary);

    if(b->error[0]) {
        canvas_draw_str_aligned(canvas, 64, 30, AlignCenter, AlignCenter, b->error);
        canvas_draw_str_aligned(canvas, 64, 46, AlignCenter, AlignCenter, "Back to return");
        return;
    }
    if(b->loading && b->received == 0) {
        canvas_draw_str_aligned(canvas, 64, 36, AlignCenter, AlignCenter, "Loading...");
        return;
    }
    uint8_t rows = zr_browse_rows(b);
    if(rows == 0) {
        canvas_draw_str_aligned(canvas, 64, 36, AlignCenter, AlignCenter, "Nothing here");
        return;
    }
    if(b->selected >= rows) b->selected = 0;
    if(b->selected < app->browse_top) app->browse_top = b->selected;
    if(b->selected >= app->browse_top + ZR_ROWS) app->browse_top = b->selected - ZR_ROWS + 1;
    if(app->browse_top >= rows) app->browse_top = 0;

    for(uint8_t r = 0; r < ZR_ROWS; r++) {
        uint8_t row = app->browse_top + r;
        if(row >= rows) break;
        int y = ZR_LIST_TOP + r * ZR_ROW_HEIGHT;
        if(row == b->selected) {
            canvas_set_color(canvas, ColorBlack);
            canvas_draw_box(canvas, 0, y, 123, ZR_ROW_HEIGHT);
            canvas_set_color(canvas, ColorWhite);
        }
        uint8_t item = 0;
        ZrRowType type = zr_browse_row(b, row, &item);
        if(type == ZrRowPrevious) {
            canvas_draw_str(canvas, 2, y + 8, "< Previous");
        } else if(type == ZrRowMore) {
            char more[24];
            snprintf(
                more,
                sizeof(more),
                "More (%lu left)",
                (unsigned long)(b->total - b->offset - b->count));
            canvas_draw_str(canvas, 2, y + 8, more);
        } else {
            const ZrBrowseItem* it = &b->items[item];
            bool opens = it->flags & ZR_BROWSE_EXPANDABLE;
            if(opens) canvas_draw_str_aligned(canvas, 121, y + 1, AlignRight, AlignTop, ">");
            zr_draw_fit(canvas, 2, y + 8, it->name[0] ? it->name : "...", opens ? 110 : 118);
        }
        canvas_set_color(canvas, ColorBlack);
    }
    if(rows > ZR_ROWS) {
        elements_scrollbar_pos(canvas, 127, ZR_LIST_TOP, 64 - ZR_LIST_TOP, b->selected, rows);
    }
}

static void zr_browser_input(ZrApp* app, const InputEvent* input) {
    ZrProto* proto = &app->proto;
    ZrBrowse* b = &proto->browse;
    bool press = input->type == InputTypeShort || input->type == InputTypeRepeat;
    bool shortpress = input->type == InputTypeShort;

    if((input->key == InputKeyBack || input->key == InputKeyLeft) && shortpress) {
        zr_proto_browse_back(proto); // closes the browser at the top level
        app->browse_top = 0;
        return;
    }
    if(b->loading || b->error[0]) return;
    uint8_t rows = zr_browse_rows(b);
    if(rows == 0) return;

    if(input->key == InputKeyUp && press) {
        b->selected = b->selected == 0 ? rows - 1 : b->selected - 1;
        return;
    }
    if(input->key == InputKeyDown && press) {
        b->selected = b->selected + 1 >= rows ? 0 : b->selected + 1;
        return;
    }
    if(!shortpress || (input->key != InputKeyOk && input->key != InputKeyRight)) return;

    uint8_t item = 0;
    ZrRowType type = zr_browse_row(b, b->selected, &item);
    if(type == ZrRowPrevious) {
        uint32_t offset = b->offset > ZR_BROWSE_PAGE ? b->offset - ZR_BROWSE_PAGE : 0;
        zr_proto_browse_page(proto, offset);
        app->browse_top = 0;
    } else if(type == ZrRowMore) {
        zr_proto_browse_page(proto, b->offset + b->count);
        app->browse_top = 0;
    } else {
        const ZrBrowseItem* it = &b->items[item];
        // OK plays what can be played; Right (or OK on a folder) opens it
        bool play = input->key == InputKeyOk &&
                    (it->flags & (ZR_BROWSE_PLAYABLE | ZR_BROWSE_COMMAND));
        if(play) {
            if(zr_proto_browse_play(proto, item)) {
                notification_message(app->notifications, &sequence_blink_blue_10);
                // Picking an option is the end of it: back to the entity list
                if(zr_is_select(proto->entities[b->entity].kind)) zr_proto_browse_close(proto);
            }
        } else if(it->flags & ZR_BROWSE_EXPANDABLE) {
            zr_proto_browse_enter(proto, item, b->selected);
            app->browse_top = 0;
        }
    }
}

static void zr_draw_note(Canvas* canvas, const ZrNotification* note) {
    canvas_set_font(canvas, FontPrimary);
    zr_draw_fit(canvas, 2, 9, note->title[0] ? note->title : "Home Assistant", 124);
    canvas_draw_line(canvas, 0, 11, 127, 11);
    canvas_set_font(canvas, FontSecondary);
    elements_text_box(canvas, 2, 13, 124, 40, AlignLeft, AlignTop, note->text, true);
    canvas_draw_str_aligned(canvas, 126, 63, AlignRight, AlignBottom, "any key: OK");
}

static bool zr_update_screen(const ZrUpdate* u) {
    return u->state != ZrUpdateIdle;
}

static void zr_draw_update(Canvas* canvas, const ZrUpdate* u) {
    char line[48];
    switch(u->state) {
    case ZrUpdateOffered:
        zr_draw_header(canvas, "update");
        snprintf(line, sizeof(line), "HA Remote %s is available", u->version);
        canvas_draw_str(canvas, 2, 24, line);
        snprintf(
            line,
            sizeof(line),
            "You have %s. %lu KB",
            ZR_APP_VERSION,
            (unsigned long)((u->size + 1023) / 1024));
        canvas_draw_str(canvas, 2, 35, line);
        canvas_draw_str(canvas, 2, 62, "OK: install   Back: not now");
        break;
    case ZrUpdateRequested:
    case ZrUpdateReceiving: {
        zr_draw_header(canvas, "updating");
        snprintf(line, sizeof(line), "Downloading %s...", u->version);
        canvas_draw_str(canvas, 2, 24, line);
        float progress = u->size ? (float)u->received / (float)u->size : 0.0f;
        elements_progress_bar(canvas, 2, 30, 124, progress);
        canvas_draw_str(canvas, 2, 52, "Keep the app open, near");
        canvas_draw_str(canvas, 2, 62, "a Bluetooth proxy");
        break;
    }
    case ZrUpdateReady:
        zr_draw_header(canvas, "update");
        snprintf(line, sizeof(line), "HA Remote %s downloaded", u->version);
        canvas_draw_str(canvas, 2, 24, line);
        canvas_draw_str(canvas, 2, 35, "The app restarts to install it.");
        canvas_draw_str(canvas, 2, 62, "OK: install   Back: later");
        break;
    case ZrUpdateFailed:
        zr_draw_header(canvas, "update");
        canvas_draw_str(canvas, 2, 24, "The update failed:");
        canvas_draw_str(canvas, 2, 35, u->error);
        canvas_draw_str(canvas, 2, 62, "Back: dismiss");
        break;
    default:
        break;
    }
}

static void zr_draw_callback(Canvas* canvas, void* context) {
    ZrApp* app = context;
    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    ZrProto* proto = &app->proto;
    bool connected = app->link_up;
    canvas_clear(canvas);

    if(proto->note.active) {
        zr_draw_note(canvas, &proto->note);
    } else if(zr_update_screen(&proto->update)) {
        zr_draw_update(canvas, &proto->update);
    } else if(!proto->paired) {
        zr_draw_header(canvas, connected ? "linked" : "not paired");
        canvas_set_font(canvas, FontSecondary);
        canvas_draw_str(canvas, 2, 22, "Add Zero Remote in Home");
        canvas_draw_str(canvas, 2, 32, "Assistant, enter this PIN:");
        canvas_set_font(canvas, FontBigNumbers);
        canvas_draw_str_aligned(canvas, 64, 38, AlignCenter, AlignTop, proto->pin);
    } else if(!connected || proto->session != ZrSessionReady) {
        zr_draw_header(canvas, connected ? "linking" : "waiting");
        canvas_set_font(canvas, FontSecondary);
        canvas_draw_str(canvas, 2, 24, connected ? "Connecting to" : "Waiting for");
        canvas_draw_str(canvas, 2, 34, "Home Assistant...");
        canvas_draw_str(canvas, 2, 50, "Keep a Bluetooth proxy nearby");
        canvas_draw_str(canvas, 2, 60, "Hold OK to unpair");
    } else if(!proto->list_complete) {
        zr_draw_header(canvas, "online");
        canvas_set_font(canvas, FontSecondary);
        char line[32];
        snprintf(line, sizeof(line), "Loading %u of %u...", proto->received, proto->count);
        canvas_draw_str_aligned(canvas, 64, 36, AlignCenter, AlignCenter, line);
    } else if(proto->count == 0) {
        zr_draw_header(canvas, "online");
        canvas_set_font(canvas, FontSecondary);
        canvas_draw_str(canvas, 2, 26, "No entities yet. Pick them");
        canvas_draw_str(canvas, 2, 36, "in Home Assistant: Zero");
        canvas_draw_str(canvas, 2, 46, "Remote > Configure.");
    } else if(proto->browse.active) {
        zr_draw_browser(canvas, app);
    } else {
        zr_draw_header(canvas, "online");
        zr_draw_list(canvas, app);
    }
    furi_mutex_release(app->mutex);
}

static void zr_input_callback(InputEvent* input, void* context) {
    ZrApp* app = context;
    ZrEvent event = {.type = ZrEventTypeInput, .input = *input};
    furi_message_queue_put(app->queue, &event, FuriWaitForever);
}

/* ---------- input ---------- */

static void zr_move(ZrApp* app, int delta) {
    uint8_t count = app->proto.count;
    if(count == 0) return;
    int sel = (int)app->selected + delta;
    if(sel < 0) sel = count - 1;
    if(sel >= count) sel = 0;
    app->selected = (uint8_t)sel;
    if(app->selected < app->top) app->top = app->selected;
    if(app->selected >= app->top + ZR_ROWS) app->top = app->selected - ZR_ROWS + 1;
}

/* Returns false to exit */
static bool zr_handle_input(ZrApp* app, const InputEvent* input) {
    ZrProto* proto = &app->proto;
    if(proto->note.active) {
        // Any key dismisses a notification (and stops a find alert)
        if(input->type == InputTypeShort || input->type == InputTypeLong) {
            proto->note.active = false;
        }
        return true;
    }
    ZrUpdate* update = &proto->update;
    if(zr_update_screen(update)) {
        if(input->type != InputTypeShort) return true;
        if(input->key == InputKeyOk && update->state == ZrUpdateOffered) {
            zr_proto_update_accept(proto);
        } else if(input->key == InputKeyOk && update->state == ZrUpdateReady) {
            update->install_when_ready = true; // the main loop installs it
        } else if(input->key == InputKeyBack) {
            zr_proto_update_decline(proto); // not while downloading
        }
        return true;
    }
    bool in_list = proto->session == ZrSessionReady && proto->list_complete && proto->count > 0;
    if(in_list && proto->browse.active) {
        zr_browser_input(app, input);
        return true;
    }
    if(input->key == InputKeyBack && input->type == InputTypeShort) return false;

    bool press = input->type == InputTypeShort || input->type == InputTypeRepeat;

    if(!in_list) {
        if(input->key == InputKeyOk && input->type == InputTypeLong && proto->paired) {
            zr_proto_unpair(proto);
            notification_message(app->notifications, &sequence_single_vibro);
            bt_disconnect(app->bt); // Home Assistant has to pair again anyway
            furi_hal_bt_start_advertising();
        }
        return true;
    }

    if(app->selected >= proto->count) app->selected = 0;
    const char* action = NULL;
    if(input->key == InputKeyUp && press) {
        zr_move(app, -1);
    } else if(input->key == InputKeyDown && press) {
        zr_move(app, 1);
    } else if(
        input->key == InputKeyOk && input->type == InputTypeLong &&
        strcmp(proto->entities[app->selected].kind, "light") == 0) {
        // Hold OK on a light: brightness and color menu
        zr_proto_browse_open(proto, app->selected);
        app->browse_top = 0;
        return true;
    } else if(input->key == InputKeyOk && input->type == InputTypeShort) {
        const char* kind = proto->entities[app->selected].kind;
        if(strcmp(kind, "media_player") == 0 || zr_is_select(kind)) {
            // A media player opens its library, a select its options
            zr_proto_browse_open(proto, app->selected);
            app->browse_top = 0;
            return true;
        }
        action = "ok";
    } else if(input->key == InputKeyLeft && press) {
        action = "left";
    } else if(input->key == InputKeyRight && press) {
        action = "right";
    }
    if(action && zr_proto_command(proto, app->selected, action)) {
        notification_message(app->notifications, &sequence_blink_blue_10);
    }
    return true;
}

/* ---------- battery and notifications, checked about once a second ---------- */

static void zr_tick(ZrApp* app) {
    ZrProto* proto = &app->proto;
    uint32_t now = furi_get_tick();

    if(proto->session != ZrSessionReady) {
        app->battery_sent_at = 0;
        app->version_sent = false;
    } else {
        if(!app->version_sent) {
            uint16_t major = 0, minor = 0;
            furi_hal_info_get_api_version(&major, &minor);
            const Version* fw = furi_hal_version_get_firmware_version();
            app->version_sent = zr_proto_version(
                proto, ZR_APP_VERSION, fw ? version_get_firmware_origin(fw) : "", major, minor);
        }
        uint8_t pct = furi_hal_power_get_pct();
        bool charging = furi_hal_power_is_charging();
        bool changed = pct != app->battery_pct || charging != app->battery_charging;
        if(app->battery_sent_at == 0 || changed ||
           now - app->battery_sent_at >= furi_ms_to_ticks(ZR_BATTERY_EVERY_MS)) {
            if(zr_proto_battery(proto, pct, charging)) {
                app->battery_sent_at = now ? now : 1;
                app->battery_pct = pct;
                app->battery_charging = charging;
            }
        }
    }

    ZrUpdate* update = &proto->update;
    if(update->state == ZrUpdateReady && update->install_when_ready && !app->exit_to_install) {
        if(zr_install_update(app)) {
            app->exit_to_install = true;
        } else {
            update->state = ZrUpdateFailed;
            strlcpy(update->error, "Can't copy it on the SD card", sizeof(update->error));
        }
    }

    ZrNotification* note = &proto->note;
    if(note->active && note->serial != app->note_serial) {
        app->note_serial = note->serial;
        app->note_started_at = now;
        app->note_alert_at = now;
        notification_message(
            app->notifications, note->find ? &sequence_audiovisual_alert : &sequence_success);
        notification_message(app->notifications, &sequence_display_backlight_on);
    } else if(note->active && note->find) {
        if(now - app->note_started_at >= furi_ms_to_ticks(ZR_FIND_FOR_MS)) {
            note->find = false; // give up after a minute; the message stays
        } else if(now - app->note_alert_at >= furi_ms_to_ticks(ZR_FIND_EVERY_MS)) {
            app->note_alert_at = now;
            notification_message(app->notifications, &sequence_audiovisual_alert);
        }
    }
}

/* ---------- BLE start / stop ---------- */

static void zr_bt_start(ZrApp* app) {
    app->bt = furi_record_open(RECORD_BT);
    bt_disconnect(app->bt);
    furi_delay_ms(200); // let the radio core finish writing its storage
    bt_keys_storage_set_storage_path(app->bt, ZR_KEYS_PATH);

    app->profile_params.callback = zr_profile_callback;
    app->profile_params.context = app;
    app->profile = bt_profile_start(app->bt, ble_profile_zr, &app->profile_params);
    if(!app->profile) {
        FURI_LOG_E(TAG, "Failed to start profile");
        return;
    }
    bt_set_status_changed_callback(app->bt, zr_bt_status_callback, app);
    furi_hal_bt_start_advertising();
}

static void zr_bt_stop(ZrApp* app) {
    bt_set_status_changed_callback(app->bt, NULL, NULL);
    bt_disconnect(app->bt);
    furi_delay_ms(200);
    bt_keys_storage_set_default_path(app->bt);
    furi_check(bt_profile_restore_default(app->bt));
    furi_record_close(RECORD_BT);
    app->profile = NULL;
}

/* ---------- app ---------- */

int32_t ha_remote_app(void* p) {
    const char* args = p;
    ZrApp* app = malloc(sizeof(ZrApp));
    memset(app, 0, sizeof(ZrApp));

    app->queue = furi_message_queue_alloc(16, sizeof(ZrEvent));
    app->mutex = furi_mutex_alloc(FuriMutexTypeNormal);
    app->rx = furi_stream_buffer_alloc(ZR_RX_BUFFER, 1);
    app->notifications = furi_record_open(RECORD_NOTIFICATION);
    app->storage = furi_record_open(RECORD_STORAGE);

    ZrProtoCallbacks callbacks = {
        .send = zr_proto_send,
        .random = zr_proto_random,
        .token_changed = zr_proto_token_changed,
        .update_open = zr_update_open,
        .update_write = zr_update_write,
        .update_finish = zr_update_finish,
        .ctx = app,
    };
    zr_proto_init(&app->proto, &callbacks);
    uint8_t token[ZR_TOKEN_LEN];
    if(zr_token_load(app, token)) zr_proto_set_token(&app->proto, token);
    zr_update_startup(app, args);

    app->view_port = view_port_alloc();
    view_port_draw_callback_set(app->view_port, zr_draw_callback, app);
    view_port_input_callback_set(app->view_port, zr_input_callback, app);
    app->gui = furi_record_open(RECORD_GUI);
    gui_add_view_port(app->gui, app->view_port, GuiLayerFullscreen);

    zr_bt_start(app);

    bool running = app->profile != NULL;
    ZrEvent event;
    while(running) {
        if(furi_message_queue_get(app->queue, &event, furi_ms_to_ticks(1000)) != FuriStatusOk) {
            furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
            zr_tick(app);
            if(app->exit_to_install) running = false;
            furi_mutex_release(app->mutex);
            continue;
        }

        furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
        switch(event.type) {
        case ZrEventTypeInput:
            running = zr_handle_input(app, &event.input);
            break;
        case ZrEventTypeLinkUp:
            app->link_up = true;
            break;
        case ZrEventTypeLinkDown:
            app->link_up = false;
            zr_proto_disconnected(&app->proto);
            furi_stream_buffer_reset(app->rx);
            break;
        case ZrEventTypeRx: {
            app->link_up = true; // in case the subscription event was missed
            uint8_t buf[64];
            size_t n;
            while((n = furi_stream_buffer_receive(app->rx, buf, sizeof(buf), 0)) > 0) {
                zr_proto_feed(&app->proto, buf, n);
            }
            if(app->selected >= app->proto.count) {
                app->selected = 0;
                app->top = 0;
            }
            break;
        }
        case ZrEventTypeBtStatus:
            // Without pairing the firmware never reports "connected", but after
            // a disconnect it restarts advertising, which shows up here
            if(event.bt_status != BtStatusConnected && app->link_up) {
                app->link_up = false;
                zr_proto_disconnected(&app->proto);
                furi_stream_buffer_reset(app->rx);
            }
            break;
        }
        zr_tick(app);
        if(app->exit_to_install) running = false; // the new version takes over
        furi_mutex_release(app->mutex);
        view_port_update(app->view_port);
    }

    zr_bt_stop(app);
    if(app->update_file) {
        storage_file_close(app->update_file);
        storage_file_free(app->update_file);
    }

    gui_remove_view_port(app->gui, app->view_port);
    view_port_free(app->view_port);
    furi_record_close(RECORD_GUI);
    furi_record_close(RECORD_STORAGE);
    furi_record_close(RECORD_NOTIFICATION);
    furi_stream_buffer_free(app->rx);
    furi_mutex_free(app->mutex);
    furi_message_queue_free(app->queue);
    free(app);
    return 0;
}
