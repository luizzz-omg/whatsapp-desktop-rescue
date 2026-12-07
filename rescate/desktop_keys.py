"""Opening the native databases of WhatsApp Desktop (Microsoft Store app, WebView2 based).

Chain (must run on the same Windows user and PC where WhatsApp Desktop was used):
1. LocalState/session.db is encrypted with the first 32 bytes of DPAPI-NG("LOCAL=user") applied to a fixed value.
2. session.db → session_accounts.clientKey of the most recently active account.
3. The account folder is LocalState/sessions/<SHA1(clientKey) in upper-case hex>.
4. aux = PBKDF2-SHA256(clientKey, deviceId, 10000, 32); iv = PBKDF2-SHA256(aux, deviceId, 10000, 16);
   settings key = AES-256-CBC(aux, iv).encrypt(fixed value) (PKCS#7, 32 bytes);
   deviceId = GetOfflineDeviceUniqueID(salt = "cv1g1gv" in UTF-16LE).
5. nativeSettings.db-wal (decrypted with the settings key) holds key 1 (genericStorage.db, messages) and
   key 2 (mediaDownloads.db).
Credit: the method was published by the ZAPiXDESK project for WhatsApp Desktop forensics.
"""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives import hashes, padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from . import sqlcrypt, winapi

FIXED = bytes.fromhex("23a7f19c11e5bd784235c96f85d24913")
DEVICE_SALT = "cv1g1gv".encode("utf-16-le")


class KeyError_(RuntimeError):
    pass


@dataclass
class NativeKeys:
    account_folder: str
    messages_key: bytes | None
    media_key: bytes | None


def _pbkdf2(secret: bytes, salt: bytes, length: int) -> bytes:
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=length, salt=salt, iterations=10000).derive(secret)


def session_db_key() -> bytes:
    return winapi.dpapi_ng_protect(FIXED)[:32]


def client_key(local_state: Path) -> bytes:
    """Decrypt a COPY of session.db (+wal) and read the active account's clientKey."""
    db, wal = local_state / "session.db", local_state / "session.db-wal"
    if not db.is_file():
        raise KeyError_("No se encontró session.db: WhatsApp Desktop no tiene una sesión guardada.")
    key = session_db_key()
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "session.db"
        sqlcrypt.decrypt_database(key, db, wal if wal.is_file() else None, out)
        con = sqlite3.connect(out.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            row = con.execute("SELECT clientKey FROM session_accounts WHERE clientKey IS NOT NULL "
                              "ORDER BY lastActiveTimestamp DESC LIMIT 1").fetchone()
        except sqlite3.DatabaseError as e:
            raise KeyError_("No se pudo abrir session.db con la protección de este usuario de Windows. "
                            "¿Es el mismo PC y usuario donde se usó WhatsApp Desktop?") from e
        finally:
            con.close()
    if not row or not isinstance(row[0], bytes):
        raise KeyError_("La sesión no tiene una cuenta activa.")
    return row[0]


def settings_key(client: bytes) -> bytes:
    device = winapi.offline_device_id(DEVICE_SALT)
    aux = _pbkdf2(client, device, 32)
    iv = _pbkdf2(aux, device, 16)
    pad = padding.PKCS7(128).padder()
    data = pad.update(FIXED) + pad.finalize()
    enc = Cipher(algorithms.AES(aux), modes.CBC(iv)).encryptor()
    return enc.update(data) + enc.finalize()


def native_keys(local_state: Path) -> NativeKeys:
    client = client_key(local_state)
    folder = hashlib.sha1(client).hexdigest().upper()
    account = local_state / "sessions" / folder
    if not account.is_dir():
        raise KeyError_("La carpeta de la cuenta no coincide con la sesión guardada.")
    wal = account / "nativeSettings.db-wal"
    if not wal.is_file() or wal.stat().st_size < 4152:
        raise KeyError_("El registro de configuración nativa está vacío; no hay claves que leer.")
    plain = sqlcrypt.decrypt_wal(settings_key(client), wal.read_bytes())
    found = sqlcrypt.settings_keys(plain)
    return NativeKeys(folder, found.get(1), found.get(2))
