/** Small SHA-256 and HMAC-SHA256, enough for HA Remote's pairing check. */
#pragma once

#include <stddef.h>
#include <stdint.h>

#define ZR_SHA256_LEN (32)

typedef struct {
    uint32_t state[8];
    uint64_t bit_len;
    uint8_t block[64];
    size_t block_len;
} ZrSha256;

void zr_sha256_init(ZrSha256* ctx);
void zr_sha256_update(ZrSha256* ctx, const uint8_t* data, size_t len);
void zr_sha256_final(ZrSha256* ctx, uint8_t out[ZR_SHA256_LEN]);

void zr_hmac_sha256(
    const uint8_t* key,
    size_t key_len,
    const uint8_t* msg,
    size_t msg_len,
    uint8_t out[ZR_SHA256_LEN]);
