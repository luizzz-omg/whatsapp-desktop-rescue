import hashlib
import os
import sqlite3
import tempfile
import zlib

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from rescate import crypt15


def _sqlite_bytes() -> bytes:
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "t.db")
        con = sqlite3.connect(p)
        con.execute("CREATE TABLE message(_id INTEGER PRIMARY KEY, key_id TEXT, text_data TEXT)")
        con.executemany("INSERT INTO message(key_id,text_data) VALUES(?,?)", [(f"K{i}", f"hola {i}") for i in range(50)])
        con.commit(); con.close()
        return open(p, "rb").read()


def _fake_backup(root: bytes, plain: bytes, level: int = 9) -> bytes:
    iv = os.urandom(16)
    # field 1 varint 1, field 3 {field 1: iv}, field 4 {"2.26.0.0"}
    meta = b"\x0a\x082.26.0.0"
    header = b"\x08\x01" + b"\x1a\x12\x0a\x10" + iv + b"\x22" + bytes([len(meta)]) + meta
    ct = AESGCM(crypt15.backup_key(root)).encrypt(iv, zlib.compress(plain, level), None)
    out = bytes([len(header)]) + header + ct
    return out + hashlib.md5(out).digest()


def test_parse_key():
    assert len(crypt15.parse_key("ab" * 32)) == 32
    assert crypt15.parse_key(" ".join(["abcd"] * 16)) == bytes.fromhex("abcd" * 16)
    with pytest.raises(crypt15.Crypt15Error):
        crypt15.parse_key("abc")


def test_roundtrip_with_new_iv():
    root = os.urandom(32)
    plain = _sqlite_bytes()
    data = _fake_backup(root, plain)
    sq, level, ref = crypt15.decrypt_to_sqlite(data, root)
    assert sq == plain and level == 9 and ref.app_version == "2.26.0.0"
    again = crypt15.encrypt_like(ref, sq, root, level)
    sq2, _, ref2 = crypt15.decrypt_to_sqlite(again, root)
    assert sq2 == plain
    assert ref2.iv != ref.iv
    assert ref2.header[:ref.iv_offset] == ref.header[:ref.iv_offset]


def test_wrong_key_and_damage_are_detected():
    root = os.urandom(32)
    data = _fake_backup(root, _sqlite_bytes())
    with pytest.raises(crypt15.Crypt15Error):
        crypt15.decrypt_to_sqlite(data, os.urandom(32))
    damaged = bytearray(data); damaged[len(data) // 2] ^= 1
    with pytest.raises(crypt15.Crypt15Error):
        crypt15.decrypt_to_sqlite(bytes(damaged), root)
