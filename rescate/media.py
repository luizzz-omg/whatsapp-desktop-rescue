"""Attachments: recovering files from WhatsApp Desktop's caches, decrypting them, and (optionally) downloading
recent ones from WhatsApp's media server with the keys stored by the app.

WhatsApp media encryption: HKDF-SHA256(mediaKey, info="WhatsApp <Image|Video|Audio|Document> Keys", 112 bytes)
→ iv[0:16], aes_key[16:48], mac_key[48:80]; file = AES-256-CBC(plain) + first 10 bytes of HMAC-SHA256(iv+ct).
Every accepted file is checked against the message's own SHA-256 (filehash).
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import http.client
import re
import ssl
import sys
import zlib
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlsplit

from cryptography.hazmat.primitives import hashes, padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import indexeddb  # noqa: F401  (puts the vendored reader on sys.path)
from ccl_chromium_reader import ccl_chromium_cache as cache  # noqa: E402

KEY_INFO = {"image": "Image", "sticker": "Image", "video": "Video", "ptv": "Video", "audio": "Audio",
            "ptt": "Audio", "document": "Document"}
MEDIA_TYPES = set(KEY_INFO)


def b64(value) -> bytes:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if not isinstance(value, str) or not value:
        return b""
    try:
        return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_")
    except ValueError:
        try:
            return base64.b64decode(value + "=" * (-len(value) % 4))
        except ValueError:
            return b""


def decrypt(payload: bytes, media_key: bytes, kind: str, filehash: bytes | None = None) -> bytes:
    info = KEY_INFO.get(kind)
    if len(media_key) != 32 or not info or len(payload) < 26 or (len(payload) - 10) % 16:
        return b""
    m = HKDF(algorithm=hashes.SHA256(), length=112, salt=None, info=f"WhatsApp {info} Keys".encode()).derive(media_key)
    iv, key, mac_key = m[:16], m[16:48], m[48:80]
    ct, mac = payload[:-10], payload[-10:]
    if not hmac.compare_digest(hmac.digest(mac_key, iv + ct, "sha256")[:10], mac):
        return b""
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    try:
        un = padding.PKCS7(128).unpadder()
        plain = un.update(dec.update(ct) + dec.finalize()) + un.finalize()
    except ValueError:
        return b""
    if filehash and len(filehash) == 32 and hashlib.sha256(plain).digest() != filehash:
        return b""
    return plain


EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif", "video/mp4": "mp4",
       "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/aac": "aac", "audio/ogg": "ogg", "application/pdf": "pdf",
       "audio/ogg; codecs=opus": "opus"}


def extension(mime: str | None, kind: str, data: bytes = b"") -> str:
    if kind == "ptt":
        return "opus"
    if mime in EXT:
        return EXT[mime]
    base = (mime or "").split(";")[0]
    if base in EXT:
        return EXT[base]
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"\x89PNG"):
        return "png"
    if data.startswith(b"%PDF"):
        return "pdf"
    if data[4:8] == b"ftyp":
        return "mp4"
    if data.startswith(b"OggS"):
        return "ogg"
    return "bin"


@dataclass
class Resource:
    data: bytes
    url: str


def _decode_body(content: bytes, encoding: str) -> bytes | None:
    try:
        if encoding == "gzip":
            return gzip.decompress(content)
        if encoding == "deflate":
            return zlib.decompress(content)
        if encoding == "zstd":
            try:
                from compression import zstd  # Python 3.14+
                return zstd.decompress(content)
            except ImportError:
                return None
        if encoding == "br":
            try:
                import brotli  # optional
                return brotli.decompress(content)
            except ImportError:
                return None
        return content
    except Exception:
        return None


def cache_resources(capture: Path):
    """Yield every cached response body from the HTTP cache, CacheStorage and WebStorage of the copy."""
    folder = capture / "Cache" / "Cache_Data"
    if folder.is_dir():
        try:
            with cache.guess_cache_class(folder)(folder) as http_cache:
                for key in dict.fromkeys(http_cache.keys()):
                    url = cache.CacheKey(key).url
                    try:
                        metas = http_cache.get_metadata(key); datas = http_cache.get_cachefile(key)
                    except Exception:
                        continue
                    for headers, content in zip(metas, datas):
                        if not content:
                            continue
                        enc = (headers.get_attribute("content-encoding") or [""])[0] if headers else ""
                        body = _decode_body(content, enc)
                        if body:
                            yield Resource(body, url)
        except Exception:
            pass
    for base in (capture / "CacheStorage", capture / "WebStorage"):
        if not base.is_dir():
            continue
        for f in base.rglob("*_0"):
            try:
                with cache.SimpleCacheFile(f) as item:
                    if body := item.get_stream_1():
                        m = re.search(r"https?://\S+", item.key)
                        yield Resource(body, m[0] if m else "")
            except Exception:
                continue


def _path_key(url) -> str:
    return unquote(urlsplit(url).path) if isinstance(url, str) and url else ""


def _token(url: str) -> bytes:
    for part in _path_key(url).split("/"):
        t = b64(part)
        if len(t) == 32:
            return t
    return b""


def match_cache(capture: Path, messages: list[dict], store, log=print) -> int:
    """Find each media message's file in the caches. `store(plain_bytes, msg)` saves it. Returns files found."""
    by_plain, by_enc, by_path = {}, {}, {}
    for m in messages:
        if m.get("type") not in MEDIA_TYPES:
            continue
        fh, eh = b64(m.get("filehash")), b64(m.get("encFilehash"))
        if len(fh) == 32:
            by_plain.setdefault(fh, []).append(m)
        if len(eh) == 32:
            by_enc.setdefault(eh, []).append(m)
        for u in (m.get("directPath"), m.get("deprecatedMms3Url"), m.get("staticUrl")):
            if p := _path_key(u):
                by_path.setdefault(p, []).append(m)
    found = 0
    seen = set()
    for res in cache_resources(capture):
        digest = hashlib.sha256(res.data).digest()
        cands = by_plain.get(digest, []) + by_plain.get(_token(res.url), []) + by_enc.get(digest, []) + by_path.get(_path_key(res.url), [])
        for m in cands:
            fh = b64(m.get("filehash"))
            if fh in seen:
                continue
            plain = res.data if digest == fh else decrypt(res.data, b64(m.get("mediaKey")), m.get("type"), fh)
            if plain and hashlib.sha256(plain).digest() == fh:
                store(plain, m); seen.add(fh); found += 1
    log(f"Adjuntos encontrados en las cachés: {found}")
    return found


def download(message: dict, timeout: int = 30) -> tuple[bytes | None, str]:
    """Download one attachment from mmg.whatsapp.net and verify it. Returns (plain, status)."""
    path = message.get("directPath")
    if not isinstance(path, str) or not path:
        return None, "sin_ruta"
    u = urlsplit(path)
    if u.scheme or u.netloc or not (u.path.startswith("/v/") or u.path.startswith("/o1/v/")):
        return None, "ruta_no_valida"
    conn = http.client.HTTPSConnection("mmg.whatsapp.net", timeout=timeout, context=ssl.create_default_context())
    try:
        conn.request("GET", u.path + ("?" + u.query if u.query else ""), headers={"Accept": "*/*"})
        with conn.getresponse() as r:
            if r.status != 200:
                return None, f"HTTP_{r.status}"
            data = r.read(300 * 1024 * 1024)
    except Exception as e:
        return None, "error_" + type(e).__name__
    finally:
        conn.close()
    if hashlib.sha256(data).digest() != b64(message.get("encFilehash")):
        return None, "no_coincide"
    plain = decrypt(data, b64(message.get("mediaKey")), message.get("type"), b64(message.get("filehash")))
    return (plain, "ok") if plain else (None, "no_descifra")


def thumbnail_png(data: bytes, size: int = 100) -> bytes | None:
    try:
        from PIL import Image
        with Image.open(BytesIO(data)) as im:
            im.seek(0); im = im.convert("RGB"); im.thumbnail((size, size))
            out = BytesIO(); im.save(out, "PNG"); return out.getvalue()
    except Exception:
        return None
