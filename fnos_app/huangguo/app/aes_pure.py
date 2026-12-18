#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AES-128-CBC 解密：优先 pycryptodome / openssl，最后纯 Python 兜底。

站点图片加密使用 AES-128-CBC + PKCS#7。fnOS 的 python312 运行时不保证带
pycryptodome，因此这里保留一个无依赖实现。
"""

import os
import shutil
import subprocess

try:
    from Crypto.Cipher import AES as _AES
    _HAS_CRYPTO = True
except Exception:
    _HAS_CRYPTO = False

_OPENSSL = shutil.which("openssl")


def _xtime(a):
    return ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else (a << 1) & 0xFF


def _mul(a, b):
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


def _pow(a, n):
    r = 1
    while n:
        if n & 1:
            r = _mul(r, a)
        a = _mul(a, a)
        n >>= 1
    return r


def _rotl8(x, s):
    return ((x << s) | (x >> (8 - s))) & 0xFF


def _build_tables():
    sbox = [0] * 256
    inv = [0] * 256
    for x in range(256):
        y = 0 if x == 0 else _pow(x, 254)
        s = y ^ _rotl8(y, 1) ^ _rotl8(y, 2) ^ _rotl8(y, 3) ^ _rotl8(y, 4) ^ 0x63
        sbox[x] = s
        inv[s] = x
    return sbox, inv


_SBOX, _INV_SBOX = _build_tables()
_MUL9 = [_mul(i, 9) for i in range(256)]
_MUL11 = [_mul(i, 11) for i in range(256)]
_MUL13 = [_mul(i, 13) for i in range(256)]
_MUL14 = [_mul(i, 14) for i in range(256)]


def _expand_key(key):
    if len(key) != 16:
        raise ValueError("AES-128 key must be 16 bytes")
    w = list(key)
    rcon = 1
    for i in range(4, 44):
        temp = w[(i - 1) * 4:i * 4]
        if i % 4 == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[b] for b in temp]
            temp[0] ^= rcon
            rcon = _xtime(rcon)
        base = (i - 4) * 4
        w.extend(w[base + j] ^ temp[j] for j in range(4))
    return [w[i * 16:(i + 1) * 16] for i in range(11)]


def _add_round_key(s, rk):
    return [s[i] ^ rk[i] for i in range(16)]


def _inv_shift_rows(s):
    return [
        s[0], s[13], s[10], s[7],
        s[4], s[1], s[14], s[11],
        s[8], s[5], s[2], s[15],
        s[12], s[9], s[6], s[3],
    ]


def _inv_mix_columns(s):
    out = [0] * 16
    for c in range(4):
        i = c * 4
        a0, a1, a2, a3 = s[i], s[i + 1], s[i + 2], s[i + 3]
        out[i] = _MUL14[a0] ^ _MUL11[a1] ^ _MUL13[a2] ^ _MUL9[a3]
        out[i + 1] = _MUL9[a0] ^ _MUL14[a1] ^ _MUL11[a2] ^ _MUL13[a3]
        out[i + 2] = _MUL13[a0] ^ _MUL9[a1] ^ _MUL14[a2] ^ _MUL11[a3]
        out[i + 3] = _MUL11[a0] ^ _MUL13[a1] ^ _MUL9[a2] ^ _MUL14[a3]
    return out


def _decrypt_block(block, round_keys):
    s = list(block)
    s = _add_round_key(s, round_keys[10])
    for rnd in range(9, 0, -1):
        s = _inv_shift_rows(s)
        s = [_INV_SBOX[b] for b in s]
        s = _add_round_key(s, round_keys[rnd])
        s = _inv_mix_columns(s)
    s = _inv_shift_rows(s)
    s = [_INV_SBOX[b] for b in s]
    s = _add_round_key(s, round_keys[0])
    return bytes(s)


def _pure_cbc_decrypt(key, iv, data):
    if len(data) % 16 != 0:
        raise ValueError("ciphertext length is not a multiple of 16")
    round_keys = _expand_key(key)
    prev = iv
    out = bytearray()
    for i in range(0, len(data), 16):
        block = data[i:i + 16]
        plain = _decrypt_block(block, round_keys)
        out.extend(a ^ b for a, b in zip(plain, prev))
        prev = block
    return bytes(out)


def aes_cbc_decrypt(key, iv, data):
    """AES-128-CBC 解密（NoPadding，调用方自行去 PKCS#7）"""
    if len(key) != 16 or len(iv) != 16:
        raise ValueError("key/iv must be 16 bytes")
    if len(data) % 16 != 0:
        raise ValueError("ciphertext length is not a multiple of 16")

    if _HAS_CRYPTO:
        return _AES.new(key, _AES.MODE_CBC, iv).decrypt(data)

    if _OPENSSL:
        try:
            p = subprocess.run(
                [_OPENSSL, "enc", "-d", "-aes-128-cbc", "-nopad",
                 "-K", key.hex(), "-iv", iv.hex()],
                input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=60, env={k: v for k, v in os.environ.items() if k != "TRIM_API_TOKEN"},
            )
            if p.returncode == 0 and len(p.stdout) == len(data):
                return p.stdout
        except Exception:
            pass

    return _pure_cbc_decrypt(key, iv, data)
