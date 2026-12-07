"""WhatsApp Android end-to-end encrypted backups (msgstore.db.crypt15) protected with a 64-digit key.

File layout:  varint(len(header)) | header (protobuf BackupPrefix) | AES-256-GCM ciphertext | tag (16) | md5 (16)
The header's field 3 (e2ee_key_data) holds field 1: the 16-byte IV. The md5 covers everything before it.
The AES key is derived from the 32-byte root key (the 64 hex digits) with HMAC-SHA256:
    prk = HMAC(key=zeros(32), msg=root);  key = HMAC(key=prk, msg=b"backup encryption" + b"\\x01")
The plaintext is the zlib-compressed msgstore.db SQLite file.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import zlib
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ZLIB_LEVELS = {b"x\x01": 1, b"x\x5e": 5, b"x\x9c": 6, b"x\xda": 9}


class Crypt15Error(ValueError):
    pass


def parse_key(text: str) -> bytes:
    digits = re.sub(r"[^0-9a-fA-F]", "", text or "")
    if len(digits) != 64:
        raise Crypt15Error("La clave debe tener 64 caracteres (0-9 y a-f).")
    return bytes.fromhex(digits)


def backup_key(root: bytes) -> bytes:
    prk = hmac.new(b"\x00" * 32, root, hashlib.sha256).digest()
    return hmac.new(prk, b"backup encryption" + b"\x01", hashlib.sha256).digest()


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if pos >= len(buf):
            raise Crypt15Error("Cabecera truncada")
        b = buf[pos]; pos += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, pos
        shift += 7
        if shift > 63:
            raise Crypt15Error("Varint inválido")


def _encode_varint(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F; v >>= 7
        out.append(b | (0x80 if v else 0))
        if not v:
            return bytes(out)


def _fields(buf: bytes):
    pos = 0
    while pos < len(buf):
        tag, pos = _varint(buf, pos)
        num, wt = tag >> 3, tag & 7
        if wt == 0:
            _, pos = _varint(buf, pos); yield num, wt, None, None
        elif wt == 2:
            ln, pos = _varint(buf, pos)
            yield num, wt, pos, buf[pos:pos + ln]; pos += ln
        elif wt == 1:
            pos += 8; yield num, wt, None, None
        elif wt == 5:
            pos += 4; yield num, wt, None, None
        else:
            raise Crypt15Error("Cabecera protobuf no reconocida")


@dataclass
class Backup:
    size_prefix: bytes
    header: bytes
    iv: bytes
    iv_offset: int          # offset of the IV inside header
    body: bytes             # ciphertext
    tag: bytes
    app_version: str

    def decrypt(self, root: bytes) -> bytes:
        try:
            return AESGCM(backup_key(root)).decrypt(self.iv, self.body + self.tag, None)
        except Exception as e:  # cryptography raises InvalidTag
            raise Crypt15Error("La clave no abre esta copia de seguridad (o el archivo está dañado).") from e


def read(data: bytes) -> Backup:
    size, pos = _varint(data, 0)
    header = data[pos:pos + size]
    if len(header) != size or len(data) < pos + size + 32:
        raise Crypt15Error("El archivo no parece una copia crypt15 completa.")
    iv = None; iv_off = None
    for num, wt, off, val in _fields(header):
        if num == 3 and wt == 2:
            for n2, w2, o2, v2 in _fields(val):
                if n2 == 1 and w2 == 2 and len(v2) == 16:
                    iv, iv_off = v2, off + o2
    if iv is None:
        raise Crypt15Error("No es una copia cifrada de extremo a extremo con clave de 64 dígitos (crypt15).")
    rest = data[pos + size:]
    body, tag, md5 = rest[:-32], rest[-32:-16], rest[-16:]
    if hashlib.md5(data[:-16]).digest() != md5:
        raise Crypt15Error("La huella MD5 del archivo no coincide: está incompleto o dañado.")
    m = re.search(rb"\d+\.\d+\.\d+\.\d+", header)
    return Backup(data[:pos], header, iv, iv_off, body, tag, m.group().decode() if m else "")


def decrypt_to_sqlite(data: bytes, root: bytes) -> tuple[bytes, int, Backup]:
    """Return (sqlite bytes, zlib level used by the phone, parsed backup)."""
    b = read(data)
    payload = b.decrypt(root)
    level = ZLIB_LEVELS.get(payload[:2])
    if level is None:
        raise Crypt15Error("El contenido descifrado no es una base de mensajes comprimida (¿copia de varios archivos?).")
    d = zlib.decompressobj()
    sqlite = d.decompress(payload) + d.flush()
    if not sqlite.startswith(b"SQLite format 3\x00"):
        raise Crypt15Error("El contenido descifrado no es una base SQLite.")
    return sqlite, level, b


def encrypt_like(reference: Backup, sqlite: bytes, root: bytes, level: int) -> bytes:
    """Encrypt a database with the reference backup's exact header, but a fresh random IV."""
    iv = os.urandom(16)
    header = bytearray(reference.header)
    header[reference.iv_offset:reference.iv_offset + 16] = iv
    ct = AESGCM(backup_key(root)).encrypt(iv, zlib.compress(sqlite, level), None)
    body, tag = ct[:-16], ct[-16:]
    out = _encode_varint(len(header)) + bytes(header) + body + tag
    return out + hashlib.md5(out).digest()
