#include "zr_sha256.h"

#include <string.h>

static const uint32_t k[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
    0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
    0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
    0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
    0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
    0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
    0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
    0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
    0xc67178f2};

#define ROTR(x, n) (((x) >> (n)) | ((x) << (32 - (n))))

static void zr_sha256_block(ZrSha256* ctx, const uint8_t* p) {
    uint32_t w[64];
    for(int i = 0; i < 16; i++) {
        w[i] = ((uint32_t)p[4 * i] << 24) | ((uint32_t)p[4 * i + 1] << 16) |
               ((uint32_t)p[4 * i + 2] << 8) | (uint32_t)p[4 * i + 3];
    }
    for(int i = 16; i < 64; i++) {
        uint32_t s0 = ROTR(w[i - 15], 7) ^ ROTR(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = ROTR(w[i - 2], 17) ^ ROTR(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = ctx->state[0], b = ctx->state[1], c = ctx->state[2], d = ctx->state[3];
    uint32_t e = ctx->state[4], f = ctx->state[5], g = ctx->state[6], h = ctx->state[7];
    for(int i = 0; i < 64; i++) {
        uint32_t s1 = ROTR(e, 6) ^ ROTR(e, 11) ^ ROTR(e, 25);
        uint32_t ch = (e & f) ^ (~e & g);
        uint32_t t1 = h + s1 + ch + k[i] + w[i];
        uint32_t s0 = ROTR(a, 2) ^ ROTR(a, 13) ^ ROTR(a, 22);
        uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint32_t t2 = s0 + maj;
        h = g;
        g = f;
        f = e;
        e = d + t1;
        d = c;
        c = b;
        b = a;
        a = t1 + t2;
    }
    ctx->state[0] += a;
    ctx->state[1] += b;
    ctx->state[2] += c;
    ctx->state[3] += d;
    ctx->state[4] += e;
    ctx->state[5] += f;
    ctx->state[6] += g;
    ctx->state[7] += h;
}

void zr_sha256_init(ZrSha256* ctx) {
    static const uint32_t init[8] = {
        0x6a09e667,
        0xbb67ae85,
        0x3c6ef372,
        0xa54ff53a,
        0x510e527f,
        0x9b05688c,
        0x1f83d9ab,
        0x5be0cd19};
    memcpy(ctx->state, init, sizeof(init));
    ctx->bit_len = 0;
    ctx->block_len = 0;
}

void zr_sha256_update(ZrSha256* ctx, const uint8_t* data, size_t len) {
    for(size_t i = 0; i < len; i++) {
        ctx->block[ctx->block_len++] = data[i];
        if(ctx->block_len == 64) {
            zr_sha256_block(ctx, ctx->block);
            ctx->bit_len += 512;
            ctx->block_len = 0;
        }
    }
}

void zr_sha256_final(ZrSha256* ctx, uint8_t out[ZR_SHA256_LEN]) {
    uint64_t bit_len = ctx->bit_len + (uint64_t)ctx->block_len * 8;
    uint8_t pad = 0x80;
    zr_sha256_update(ctx, &pad, 1);
    pad = 0;
    while(ctx->block_len != 56) {
        zr_sha256_update(ctx, &pad, 1);
    }
    uint8_t len_be[8];
    for(int i = 0; i < 8; i++) {
        len_be[i] = (uint8_t)(bit_len >> (56 - 8 * i));
    }
    zr_sha256_update(ctx, len_be, 8);
    for(int i = 0; i < 8; i++) {
        out[4 * i] = (uint8_t)(ctx->state[i] >> 24);
        out[4 * i + 1] = (uint8_t)(ctx->state[i] >> 16);
        out[4 * i + 2] = (uint8_t)(ctx->state[i] >> 8);
        out[4 * i + 3] = (uint8_t)ctx->state[i];
    }
}

void zr_hmac_sha256(
    const uint8_t* key,
    size_t key_len,
    const uint8_t* msg,
    size_t msg_len,
    uint8_t out[ZR_SHA256_LEN]) {
    uint8_t k0[64] = {0};
    ZrSha256 ctx;
    if(key_len > 64) {
        zr_sha256_init(&ctx);
        zr_sha256_update(&ctx, key, key_len);
        zr_sha256_final(&ctx, k0);
    } else {
        memcpy(k0, key, key_len);
    }

    uint8_t pad[64];
    uint8_t inner[ZR_SHA256_LEN];
    for(int i = 0; i < 64; i++) {
        pad[i] = k0[i] ^ 0x36;
    }
    zr_sha256_init(&ctx);
    zr_sha256_update(&ctx, pad, 64);
    zr_sha256_update(&ctx, msg, msg_len);
    zr_sha256_final(&ctx, inner);

    for(int i = 0; i < 64; i++) {
        pad[i] = k0[i] ^ 0x5c;
    }
    zr_sha256_init(&ctx);
    zr_sha256_update(&ctx, pad, 64);
    zr_sha256_update(&ctx, inner, ZR_SHA256_LEN);
    zr_sha256_final(&ctx, out);
}
