import os
import sqlite3
import struct
import tempfile
from pathlib import Path

from rescate import sqlcrypt


def _encrypt_db(key: bytes, plain: bytes) -> bytes:
    """AES-OFB is symmetric: encrypting page by page like WhatsApp Desktop, keeping the last 12 bytes as IV source.
    Real files store the IV tail in clear; for the test we keep the tail of each page unchanged."""
    out = bytearray()
    for i in range(0, len(plain), sqlcrypt.PAGE):
        page = plain[i:i + sqlcrypt.PAGE]
        body = sqlcrypt._page(key, i // sqlcrypt.PAGE + 1, page)
        out += body[:-12] + page[-12:]
    out[0x10:0x18] = plain[0x10:0x18]
    return bytes(out)


def test_page_roundtrip_keeps_header_bytes():
    key = os.urandom(32)
    plain = bytes(range(256)) * 32  # 2 pages
    enc = _encrypt_db(key, plain)
    dec = sqlcrypt.decrypt_db(key, enc)
    assert dec[0x10:0x18] == plain[0x10:0x18]
    assert dec[:-12] [:4000] == plain[:4000]


def test_committed_wal_reads_a_real_wal():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "w.db"
        con = sqlite3.connect(p)
        con.execute("PRAGMA journal_mode=WAL"); con.execute("PRAGMA wal_autocheckpoint=0")
        con.execute("CREATE TABLE t(x)")
        con.executemany("INSERT INTO t VALUES(?)", [(i,) for i in range(500)]); con.commit()
        wal = (Path(td) / "w.db-wal").read_bytes()
        con.close()
    trimmed = sqlcrypt.committed_wal(wal)
    assert trimmed and len(trimmed) <= len(wal)
    assert (len(trimmed) - sqlcrypt.WAL_HEADER) % (sqlcrypt.PAGE + sqlcrypt.FRAME_HEADER) == 0


def test_settings_scanner_finds_keys():
    # Build a fake decrypted WAL page containing a 2-column record (key=1, 32-byte blob)
    page = bytearray(sqlcrypt.PAGE)
    blob = os.urandom(32)
    rec = bytes([3, 1, 12 + 2 * 32, 1]) + blob  # header size 3, int8 key, blob(32), key value 1
    page[100:100 + len(rec)] = rec
    header = struct.pack(">IIII", 0x377F0682, 3007000, sqlcrypt.PAGE, 0) + b"\0" * 16
    frame = b"\0" * sqlcrypt.FRAME_HEADER + bytes(page)
    assert sqlcrypt.settings_keys(header + frame) == {1: blob}
