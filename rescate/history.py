"""Turning a copy of WhatsApp Desktop's data into a consolidated history (historial.sqlite + files).

Every capture is merged into the same history: messages are never deleted, text that changes is kept as a
previous version, and messages that disappear from later captures stay. Text comes from IndexedDB and, when
available, from the native message database (which WhatsApp Desktop uses for search and holds the bodies).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
from collections import Counter
from pathlib import Path

from . import desktop_keys, indexeddb, media, sqlcrypt

SCHEMA = """
CREATE TABLE IF NOT EXISTS message(id TEXT PRIMARY KEY, chat_jid TEXT, stanza_id TEXT, from_me INTEGER,
  sender_jid TEXT, ts INTEGER, type TEXT, text TEXT, meta TEXT, file_sha TEXT, first_capture TEXT, last_capture TEXT);
CREATE INDEX IF NOT EXISTS message_chat ON message(chat_jid, ts);
CREATE INDEX IF NOT EXISTS message_stanza ON message(stanza_id);
CREATE TABLE IF NOT EXISTS message_version(id TEXT, capture TEXT, type TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS conversation(jid TEXT PRIMARY KEY, title TEXT, phone_jid TEXT, kind TEXT);
CREATE TABLE IF NOT EXISTS file(sha256 TEXT PRIMARY KEY, path TEXT, mime TEXT, size INTEGER, source TEXT);
CREATE TABLE IF NOT EXISTS capture(name TEXT PRIMARY KEY, date TEXT, messages INTEGER, added INTEGER, native_text INTEGER);
"""

META_FIELDS = """mimetype filehash encFilehash mediaKey mediaKeyTimestamp directPath deprecatedMms3Url staticUrl size width
height duration isViewOnce isGif isAnimated isLottie filename pageCount scanLengths scansSidecar streamingSidecar
vcardFormattedName vcardWAids protocolMessageKey revokeTimestamp callOutcome callDuration isVideoCall
quotedStanzaID quotedParticipant quotedRemoteJid caption""".split()


def _jid(field) -> str:
    if isinstance(field, str):
        return field
    if isinstance(field, dict):
        if isinstance(field.get("_serialized"), str):
            return field["_serialized"]
        u, s = field.get("user"), field.get("server")
        if isinstance(u, str) and isinstance(s, str):
            return f"{u}@{s}"
    return ""


def stanza_from_id(mid: str) -> tuple[str | None, int | None]:
    parts = mid.split("_", 2)
    if len(parts) != 3 or parts[0] not in ("true", "false"):
        return None, None
    key = parts[2]
    bare, sep, suffix = key.rpartition("_")
    if sep and bare and "@" in suffix and suffix.rsplit("@", 1)[-1] in ("lid", "c.us", "s.whatsapp.net", "bot", "hosted", "hosted.lid"):
        key = bare
    return key, int(parts[0] == "true")


def chat_and_sender(m: dict) -> tuple[str, str]:
    mid = m.get("id", "")
    parts = mid.split("_", 2)
    outgoing = parts[0] == "true"
    remote = parts[1] if len(parts) > 2 and "@" in parts[1] else _jid(m.get("to") if outgoing else m.get("from"))
    sender = "" if outgoing else (_jid(m.get("author")) or _jid(m.get("from")))
    return remote, sender


def readable_text(m: dict) -> str:
    vals = []
    for f in ("body", "caption", "text", "description", "pollName", "title"):
        v = m.get(f)
        if isinstance(v, str) and v and v not in vals:
            vals.append(v)
    return "\n".join(vals)


def _plain(v):
    import base64
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {"b64": base64.b64encode(bytes(v)).decode()}
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if type(v).__name__ == "_Undefined":
        return None
    try:
        return {"b64": base64.b64encode(bytes(v)).decode()}
    except Exception:
        return None


def native_text(capture: Path, log=print) -> dict[int, tuple[str, int, str]]:
    """Text bodies from the native genericStorage.db of the copy.

    Uses the copy opened at capture time (nativo/mensajes.db) when present; otherwise tries to open it now, which
    only works on the same PC and Windows user.
    """
    opened = capture / "nativo" / "mensajes.db"
    if opened.is_file():
        return _read_native(opened, log)
    ls = capture / "LocalState"
    if not (ls / "session.db").is_file():
        log("La copia no incluye la base nativa; se usará solo IndexedDB.")
        return {}
    try:
        keys = desktop_keys.native_keys(ls)
    except Exception as e:
        log(f"No se pudo abrir la base nativa ({e}). Se usará solo IndexedDB.")
        return {}
    acct = ls / "sessions" / keys.account_folder
    if not keys.messages_key or not (acct / "genericStorage.db").is_file():
        return {}
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "messages.db"
        sqlcrypt.decrypt_database(keys.messages_key, acct / "genericStorage.db", acct / "genericStorage.db-wal", out)
        return _read_native(out, log)


def _read_native(path: Path, log=print) -> dict[int, tuple[str, int, str]]:
    import shutil
    # read from a temporary copy so the stored copy is never touched (SQLite may create -shm files)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / "m.db"
        shutil.copyfile(path, tmp)
        if Path(str(path) + "-wal").is_file():
            shutil.copyfile(str(path) + "-wal", str(tmp) + "-wal")
        con = sqlite3.connect(tmp)
        try:
            rows = {int(r): (j, int(t), x) for r, j, t, x in con.execute("SELECT id,chatId,timestamp,text FROM message")
                    if isinstance(r, str) and r.isdigit() and isinstance(j, str) and str(t).isdigit() and isinstance(x, str) and x}
        except sqlite3.DatabaseError as e:
            log(f"La base nativa no se pudo leer ({e}); se usará solo IndexedDB.")
            rows = {}
        finally:
            con.close()
    log(f"Textos de la base nativa: {len(rows):,}")
    return rows


def read_capture(capture: Path, log=print):
    """Return (messages(list of normalized dicts), names, phone map, raw media dicts by id)."""
    stats = Counter()
    names, phones, msgs = {}, {}, []
    with indexeddb.model_storage(capture / "IndexedDB") as db:
        stores = indexeddb.store_names(db)
        for store, fields in (("contact", ("name", "shortName", "pushname", "displayNameLID", "verifiedName", "username")),
                              ("chat", ("name",)), ("group-metadata", ("subject",))):
            if store not in stores:
                continue
            for r in indexeddb.live_records(db[store], stats):
                jid = r.get("id") if isinstance(r.get("id"), str) else ""
                name = next((r[f] for f in fields if isinstance(r.get(f), str) and r[f]), "")
                if jid and name:
                    names.setdefault(jid, name)
                if store == "contact" and jid and isinstance(r.get("phoneNumber"), str):
                    phones[jid] = r["phoneNumber"]
        log("Leyendo mensajes de IndexedDB…")
        for r in indexeddb.live_records(db["message"], stats):
            if isinstance(r.get("id"), str):
                msgs.append(r)
    log(f"Mensajes en IndexedDB: {len(msgs):,} (sin decodificar: {stats['no_decodificados']}, pendientes: {stats['pendientes']})")
    return msgs, names, phones


def describe_jid(jid: str, names: dict) -> str:
    if jid in names:
        return names[jid]
    if jid == "status@broadcast":
        return "Estados"
    if jid.endswith("@c.us") and jid.split("@")[0].isdigit():
        return "+" + jid.split("@")[0]
    return jid or "Conversación sin identificar"


def open_history(work: Path) -> sqlite3.Connection:
    work.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(work / "historial.sqlite")
    con.executescript(SCHEMA)
    return con


def process_capture(capture: Path, work: Path, log=print) -> dict:
    """Merge one capture into work/historial.sqlite and work/archivos/. Returns counts."""
    con = open_history(work)
    files_dir = work / "archivos"; files_dir.mkdir(exist_ok=True)
    name = capture.name
    raw, names, phones = read_capture(capture, log)
    native = native_text(capture, log)
    freq = Counter(r.get("rowId") for r in raw)
    seen_native = set()
    rows = []
    for r in raw:
        chat, sender = chat_and_sender(r)
        stanza, fm = stanza_from_id(r["id"])
        text = readable_text(r)
        rid = r.get("rowId")
        if rid in native and freq[rid] == 1:
            nj, nt, nb = native[rid]
            if nj == chat and isinstance(r.get("t"), (int, float)) and int(r["t"]) == nt:
                seen_native.add(rid)
                text = "\n".join(dict.fromkeys([nb] + ([text] if text and text not in nb else [])))
        meta = {k: _plain(r.get(k)) for k in META_FIELDS if k in r}
        meta = {k: v for k, v in meta.items() if v is not None}
        ts = int(r["t"]) if isinstance(r.get("t"), (int, float)) else None
        rows.append(dict(id=r["id"], chat_jid=chat, stanza_id=stanza, from_me=fm if fm is not None else int(bool(r.get("id", "").startswith("true_"))),
                         sender_jid=sender or None, ts=ts, type=r.get("type") if isinstance(r.get("type"), str) else "unknown",
                         text=text or None, meta=meta))
    for rid, (jid, ts, body) in native.items():
        if rid not in seen_native:
            rows.append(dict(id=f"nativo-{rid}", chat_jid=jid, stanza_id=None, from_me=None, sender_jid=None,
                             ts=ts, type="chat", text=body, meta={}))
    # files from the caches and from the transfers folder
    def store(plain: bytes, m: dict):
        sha = hashlib.sha256(plain).hexdigest()
        if con.execute("SELECT 1 FROM file WHERE sha256=?", (sha,)).fetchone():
            return
        ext = media.extension(m.get("mimetype"), m.get("type"), plain)
        rel = f"archivos/{sha}.{ext}"
        (work / rel).write_bytes(plain)
        con.execute("INSERT INTO file VALUES(?,?,?,?,?)", (sha, rel, m.get("mimetype"), len(plain), "caché de WhatsApp Desktop"))
    media.match_cache(capture, raw, store, log)
    wanted = {media.b64(m.get("filehash")).hex(): m for m in raw if m.get("type") in media.MEDIA_TYPES and len(media.b64(m.get("filehash"))) == 32}
    for acct in (capture / "LocalState" / "sessions").glob("*/transfers") if (capture / "LocalState" / "sessions").is_dir() else []:
        for f in acct.rglob("*"):
            if f.is_file():
                data = f.read_bytes(); sha = hashlib.sha256(data).hexdigest()
                if sha in wanted:
                    store(data, wanted[sha])
    # merge
    added = 0
    for r in rows:
        meta = json.dumps(r["meta"], ensure_ascii=False, separators=(",", ":")) if r["meta"] else None
        fh = media.b64(r["meta"].get("filehash")).hex() if r["meta"].get("filehash") else None
        old = con.execute("SELECT type,text FROM message WHERE id=?", (r["id"],)).fetchone()
        if old is None:
            con.execute("INSERT INTO message VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (r["id"], r["chat_jid"], r["stanza_id"], r["from_me"], r["sender_jid"], r["ts"], r["type"], r["text"],
                         meta, fh, name, name))
            added += 1
        else:
            if old[1] and r["text"] and old[1] != r["text"] or (old[0] != r["type"] and old[0] and r["type"] != "unknown"):
                con.execute("INSERT INTO message_version VALUES(?,?,?,?)", (r["id"], name, old[0], old[1]))
            con.execute("""UPDATE message SET last_capture=?, text=COALESCE(?,text), type=CASE WHEN ?='unknown' THEN type ELSE ? END,
                           meta=COALESCE(?,meta), file_sha=COALESCE(?,file_sha), sender_jid=COALESCE(sender_jid,?), ts=COALESCE(ts,?)
                           WHERE id=?""", (name, r["text"], r["type"], r["type"], meta, fh, r["sender_jid"], r["ts"], r["id"]))
    kinds = {"g.us": "grupo", "lid": "individual", "c.us": "individual", "broadcast": "difusión", "newsletter": "canal"}
    for jid in {r["chat_jid"] for r in rows if r["chat_jid"]}:
        con.execute("""INSERT INTO conversation VALUES(?,?,?,?) ON CONFLICT(jid) DO UPDATE SET
                       title=CASE WHEN excluded.title=excluded.jid THEN conversation.title ELSE excluded.title END,
                       phone_jid=COALESCE(excluded.phone_jid,conversation.phone_jid)""",
                    (jid, describe_jid(jid, names), phones.get(jid), kinds.get(jid.rsplit("@", 1)[-1], "otro")))
    from datetime import datetime
    con.execute("INSERT OR REPLACE INTO capture VALUES(?,?,?,?,?)", (name, datetime.now().isoformat(timespec="seconds"), len(rows), added, len(native)))
    con.commit()
    total = con.execute("SELECT COUNT(*) FROM message").fetchone()[0]
    files = con.execute("SELECT COUNT(*) FROM file").fetchone()[0]
    con.close()
    log(f"Historial: {total:,} mensajes ({added:,} nuevos en esta copia), {files:,} archivos.")
    return dict(mensajes=total, nuevos=added, archivos=files, textos_nativos=len(native))


def download_recent(work: Path, log=print, stop_after: int = 200, progress=None) -> dict:
    """Download attachments still available on WhatsApp's media server (usually only the last weeks)."""
    import time
    con = open_history(work)
    have = {r[0] for r in con.execute("SELECT sha256 FROM file")}
    cands = []
    for mid, typ, meta in con.execute("SELECT id,type,meta FROM message WHERE meta IS NOT NULL"):
        if typ not in media.MEDIA_TYPES:
            continue
        m = json.loads(meta); m["type"] = typ
        fh = media.b64(m.get("filehash"))
        if len(fh) == 32 and fh.hex() not in have and m.get("directPath") and m.get("mediaKey"):
            cands.append((m.get("mediaKeyTimestamp") or 0, fh.hex(), m)); have.add(fh.hex())
    cands.sort(key=lambda x: -x[0])
    res = Counter(); rejected = 0
    for i, (_, sha, m) in enumerate(cands, 1):
        plain, status = media.download(m)
        res[status] += 1
        if plain:
            rejected = 0
            rel = f"archivos/{sha}.{media.extension(m.get('mimetype'), m.get('type'), plain)}"
            (work / rel).write_bytes(plain)
            con.execute("INSERT OR IGNORE INTO file VALUES(?,?,?,?,?)", (sha, rel, m.get("mimetype"), len(plain), "servidor de WhatsApp"))
            con.commit()
        else:
            rejected += 1
        if progress:
            progress(i, len(cands), dict(res))
        if rejected >= stop_after:
            log(f"El servidor ya no entrega los adjuntos más antiguos (caducados); se detiene tras {stop_after} rechazos seguidos.")
            break
        time.sleep(0.15)
    con.close()
    log(f"Descarga terminada: {res.get('ok', 0)} archivos verificados.")
    return dict(res)
