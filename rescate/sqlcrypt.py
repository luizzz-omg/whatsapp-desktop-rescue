"""Encrypted SQLite pages used by WhatsApp Desktop (Microsoft Store app) for its native databases.

Each 4096-byte page is AES-OFB encrypted. The IV is the page number (little endian, 4 bytes) followed by the
last 12 bytes of the page. Bytes 0x10-0x17 of page 1 are stored in clear. WAL frames carry the same page
encryption; after decrypting, the WAL checksums must be recomputed so SQLite accepts the frames.
"""
from __future__ import annotations

import struct
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

try:  # cryptography >= 43 moved OFB to the "decrepit" module (still needed to read these files)
    from cryptography.hazmat.decrepit.ciphers.modes import OFB
except ImportError:  # older versions
    OFB = modes.OFB

PAGE = 4096
WAL_HEADER = 32
FRAME_HEADER = 24


def _page(key: bytes, number: int, data: bytes) -> bytes:
    iv = struct.pack("<i", number) + data[-12:]
    dec = Cipher(algorithms.AES(key), OFB(iv)).decryptor()
    return dec.update(data) + dec.finalize()


def decrypt_db(key: bytes, raw: bytes) -> bytes:
    out = bytearray()
    for i in range(0, len(raw), PAGE):
        out += _page(key, i // PAGE + 1, raw[i:i + PAGE])
    out[0x10:0x18] = raw[0x10:0x18]
    return bytes(out)


def _wal_checksum(data: bytes, s0: int, s1: int, big: bool) -> tuple[int, int]:
    fmt = ">II" if big else "<II"
    for x, y in struct.iter_unpack(fmt, data):
        s0 = (s0 + x + s1) & 0xFFFFFFFF
        s1 = (s1 + y + s0) & 0xFFFFFFFF
    return s0, s1


def committed_wal(raw: bytes) -> bytes:
    """Return the WAL truncated after its last committed transaction, checking every frame checksum.

    Frames written after the last commit (or with a different salt) are not part of the database state.
    """
    if len(raw) < WAL_HEADER:
        return b""
    magic, _version, page_size = struct.unpack(">III", raw[:12])
    if magic not in (0x377F0682, 0x377F0683) or page_size != PAGE:
        raise ValueError("Not a WAL file with 4096-byte pages")
    big = magic == 0x377F0683
    state = struct.unpack(">II", raw[24:32])
    if _wal_checksum(raw[:24], 0, 0, big) != state:
        raise ValueError("WAL header checksum mismatch")
    stride = PAGE + FRAME_HEADER
    last_commit = 0
    for off in range(WAL_HEADER, len(raw) - stride + 1, stride):
        frame = raw[off:off + stride]
        if frame[8:16] != raw[16:24]:
            break
        state = _wal_checksum(frame[:8] + frame[FRAME_HEADER:], *state, big)
        if state != struct.unpack(">II", frame[16:24]):
            break
        if int.from_bytes(frame[4:8], "big"):
            last_commit = off + stride
    return raw[:last_commit] if last_commit else b""


def decrypt_wal(key: bytes, raw: bytes) -> bytes:
    """Decrypt WAL frames and recompute their checksums so SQLite replays them."""
    if not raw:
        return b""
    head = raw[:WAL_HEADER]
    big = struct.unpack(">I", head[:4])[0] == 0x377F0683
    s0, s1 = struct.unpack(">II", head[24:32])
    out = bytearray(head)
    i = WAL_HEADER
    while i + FRAME_HEADER + PAGE <= len(raw):
        fh = bytearray(raw[i:i + FRAME_HEADER])
        pg = raw[i + FRAME_HEADER:i + FRAME_HEADER + PAGE]
        number = struct.unpack(">i", fh[:4])[0]
        dp = bytearray(_page(key, number, pg))
        if number == 1:
            dp[0x10:0x18] = pg[0x10:0x18]
        s0, s1 = _wal_checksum(bytes(fh[:8]), s0, s1, big)
        s0, s1 = _wal_checksum(bytes(dp), s0, s1, big)
        fh[16:24] = struct.pack(">II", s0, s1)
        out += fh + dp
        i += PAGE + FRAME_HEADER
    return bytes(out)


def decrypt_database(key: bytes, db_path: Path, wal_path: Path | None, out_path: Path) -> None:
    """Write a plain SQLite copy (and its committed WAL) of an encrypted native database."""
    out_path.write_bytes(decrypt_db(key, db_path.read_bytes()))
    wal = Path(str(out_path) + "-wal")
    if wal_path and wal_path.is_file() and wal_path.stat().st_size >= WAL_HEADER + FRAME_HEADER + PAGE:
        # WhatsApp computes the WAL checksums over the encrypted frames: trim to the last commit first.
        try:
            raw = committed_wal(wal_path.read_bytes())
        except ValueError:
            raw = b""
        if raw:
            wal.write_bytes(decrypt_wal(key, raw))


def settings_keys(wal_plain: bytes) -> dict[int, bytes]:
    """Scan decrypted nativeSettings WAL pages for (integer key, 16/32-byte blob) records.

    Key 1 opens genericStorage.db (messages); key 2 opens mediaDownloads.db. The last occurrence wins.
    """
    found: dict[int, bytes] = {}
    if len(wal_plain) < WAL_HEADER:
        return found
    page = struct.unpack(">i", wal_plain[8:12])[0] or PAGE
    off = WAL_HEADER
    b = wal_plain
    while off + FRAME_HEADER + page <= len(b):
        p0, p1 = off + FRAME_HEADER, off + FRAME_HEADER + page
        c = p0
        while c < p1 - 10:
            if b[c] == 3:
                tk, tv = b[c + 1], b[c + 2]
                if ((1 <= tk <= 6) or tk in (8, 9)) and (tv == 0 or (tv >= 12 and tv % 2 == 0)):
                    klen = {1: 1, 2: 2, 3: 3, 4: 4, 5: 6, 6: 8}.get(tk, 0)
                    kval = None
                    if tk == 8:
                        kval = 0
                    elif tk == 9:
                        kval = 1
                    elif c + 3 + klen <= p1 and klen in (1, 2, 4):
                        kval = int.from_bytes(b[c + 3:c + 3 + klen], "big", signed=True)
                    blob = (tv - 12) // 2 if tv >= 12 else 0
                    v0 = c + 3 + klen
                    if kval in (1, 2) and blob in (16, 32) and v0 + blob <= p1:
                        found[kval] = bytes(b[v0:v0 + blob])
                    c += 3 + klen + blob - 1
            c += 1
        off += FRAME_HEADER + page
    return found
