"""Merging the WhatsApp Desktop history into a decrypted Android msgstore.db (on a copy).

Rules learned from real restores (see README "Cómo funciona"):
- New rows are built from templates of column values that WhatsApp itself uses in this same database (only
  low-cardinality or dominant values), then the meaningful fields are filled with real data.
- WhatsApp orders a chat by sort_id and creates messages with sort_id = _id. The block after the "seam" (where
  the Desktop history starts) is renumbered by time above the highest _id, updating every column that points
  to message._id, and sort_id = _id is restored.
- "Waiting for this message" placeholders (type 11, no text) that the Desktop history has are deleted with their
  dependent rows and inserted again with content (updating a placeholder in place does not show in the app).
- Attachments keep their real WhatsApp metadata (media key, direct path, hashes...). If the file exists it is
  staged under Media/ with WhatsApp's naming and marked as downloaded.
- Replies get their quoted copy (message_quoted / message_quoted_media) and lookup_tables bit 2.
Nothing is invented: rows without an id, group messages without a known author, system notices, calls and
chats that cannot be matched (except one-to-one LID chats, which are created) are left out and reported.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import uuid
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from . import media

INCORP = {"chat", "image", "video", "ptt", "audio", "document", "sticker", "ptv", "revoked", "vcard", "poll_creation", "location"}
RECENT_MS = 1735000000000  # templates prefer rows written by a current WhatsApp version
ETQ = {"poll_creation": "📊 Encuesta", "location": "📍 Ubicación (no se conservaron las coordenadas)"}
FOLDERS = {"image": ("WhatsApp Images", "IMG", True), "video": ("WhatsApp Video", "VID", True),
           "gif": ("WhatsApp Animated Gifs", "VID", True), "audio": ("WhatsApp Audio", "AUD", True),
           "document": ("WhatsApp Documents", None, True), "sticker": ("WhatsApp Stickers", "STK", False),
           "ptt": ("WhatsApp Voice Notes/{week}", "PTT", False), "ptv": ("WhatsApp Video Notes/{week}", "PTV", False)}
SKIP_MSG = {"_id", "chat_row_id", "key_id", "timestamp", "received_timestamp", "text_data", "message_type", "from_me",
            "sort_id", "sender_jid_row_id", "translated_text", "view_replies_thread_id", "starred",
            "receipt_server_timestamp", "server_sts", "participant_hash"}
SKIP_MM = {"message_row_id", "chat_row_id", "file_path", "file_size", "media_key", "media_key_timestamp", "width",
           "height", "direct_path", "message_url", "mime_type", "file_length", "media_name", "file_hash", "media_duration",
           "page_count", "enc_file_hash", "thumbnail_height_width_ratio", "media_caption", "media_job_uuid", "multicast_id",
           "first_scan_sidecar", "partial_media_hash", "partial_media_enc_hash", "original_file_hash", "media_upload_handle",
           "raw_transcription_text", "doodle_id", "accessibility_label", "metadata_url", "qr_url", "dash_manifest_url",
           "e2ee_media_key", "emoji_tags", "motion_photo_presentation_offset_ms", "transferred"}
GRP = "(SELECT c._id FROM chat c JOIN jid j ON c.jid_row_id=j._id WHERE j.server='g.us')"
SUB = {"ptt": "mm.file_path LIKE '%Voice Notes%'", "audio": "mm.file_path LIKE '%WhatsApp Audio%'"}


class MergeError(RuntimeError):
    pass


def _norm(j):
    return j.replace("@c.us", "@s.whatsapp.net") if j else j


def _key_of(pmk):
    parts = (pmk or "").split("_", 2)
    if len(parts) != 3:
        return None
    k = parts[2]
    base, sep, suf = k.rpartition("_")
    return base if sep and base and "@" in suf else k


def merge(android_db: Path, work: Path, out_db: Path, media_out: Path, log=print) -> dict:
    hist = sqlite3.connect((work / "historial.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
    shutil.copyfile(android_db, out_db)
    db = sqlite3.connect(out_db)
    db.execute("PRAGMA foreign_keys=OFF")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='message' AND type='table'").fetchone():
        raise MergeError("La copia del celular no tiene el formato de mensajes esperado.")
    st, om = Counter(), Counter()
    files = {sha: work / rel for sha, rel in hist.execute("SELECT sha256,path FROM file")}
    conv = dict(hist.execute("SELECT jid,phone_jid FROM conversation"))
    rows = []
    for mid, cj, key, fm, snd, ts, typ, txt, meta in hist.execute(
            "SELECT id,chat_jid,stanza_id,from_me,sender_jid,ts,type,text,meta FROM message ORDER BY ts,id"):
        rows.append((mid, cj, key, ts, snd, fm, typ, txt, json.loads(meta) if meta else {}))
    by_key = {r[2]: r for r in rows if r[2]}

    def tables():
        return [t for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'") if t != "message" and not t.startswith("sqlite_")]

    # ------------------------------------------------------------ seam
    android_keys = {k for (k,) in db.execute("SELECT key_id FROM message")}
    excl = sorted(r[3] for r in rows if r[2] and r[3] and r[6] in INCORP and r[2] not in android_keys)
    if not excl:
        log("La copia del celular ya contiene todo lo de la computadora.")
    q = excl[min(len(excl) - 1, int(len(excl) * 0.002))] if excl else 0
    seam = int(datetime.fromtimestamp(q).replace(hour=0, minute=0, second=0).timestamp()) if excl else 0
    log(f"Inicio del historial de la computadora para unir: {datetime.fromtimestamp(seam):%Y-%m-%d}" if excl else "")

    raw = dict(db.execute("SELECT _id,raw_string FROM jid"))
    lid2pn = {raw[a]: raw[b] for a, b in db.execute("SELECT lid_row_id,jid_row_id FROM jid_map") if a in raw and b in raw} \
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='jid_map'").fetchone() else {}
    chat_jid = {c: raw.get(j) for c, j in db.execute("SELECT _id,jid_row_id FROM chat")}

    # ------------------------------------------------------------ 1. placeholders with content in the history
    remove = []
    for mid, key, chat, fm, mt, tx in db.execute("SELECT _id,key_id,chat_row_id,from_me,message_type,text_data FROM message").fetchall():
        if mt == 11 and tx is None and key in by_key:
            _, cj, _, ts, snd, lfm, typ, txt, _ = by_key[key]
            ok = (ts or 0) >= seam and typ in INCORP and not (typ == "chat" and not txt) and (1 if lfm else 0) == fm
            ok = ok and chat_jid.get(chat) in {_norm(cj), _norm(conv.get(cj)), lid2pn.get(cj)}
            ok = ok and not (cj.endswith("@g.us") and not fm and (not snd or snd.endswith("@g.us")))
            if ok:
                remove.append(mid)
    st["esperas_reemplazadas"] = len(remove)
    db.execute("CREATE TEMP TABLE q(_id INTEGER PRIMARY KEY)")
    db.executemany("INSERT INTO q VALUES(?)", [(i,) for i in remove])
    for t in tables():
        for col in [x[1] for x in db.execute(f'PRAGMA table_info("{t}")')]:
            if col == "message_row_id":
                db.execute(f'DELETE FROM "{t}" WHERE message_row_id IN (SELECT _id FROM q)')
            elif col.endswith("_message_row_id") and t != "chat":
                if db.execute(f'SELECT COUNT(*) FROM "{t}" WHERE "{col}" IN (SELECT _id FROM q)').fetchone()[0]:
                    raise MergeError(f"Referencia inesperada {t}.{col} a un mensaje en espera.")
    for col in ("display_message", "last_message", "last_read_message", "last_read_receipt_sent_message"):
        for cid, old in db.execute(f"SELECT _id,{col}_row_id FROM chat WHERE {col}_row_id IN (SELECT _id FROM q)").fetchall():
            prev = db.execute("""SELECT _id,sort_id FROM message WHERE chat_row_id=? AND sort_id<(SELECT sort_id FROM message WHERE _id=?)
                                 AND _id NOT IN (SELECT _id FROM q) ORDER BY sort_id DESC LIMIT 1""", (cid, old)).fetchone() or (None, None)
            db.execute(f"UPDATE chat SET {col}_row_id=?, {col}_sort_id=? WHERE _id=?", (prev[0], prev[1], cid))
    db.execute("DELETE FROM message WHERE _id IN (SELECT _id FROM q)")
    max_id0 = max(db.execute("SELECT COALESCE(MAX(_id),0) FROM message").fetchone()[0],
                  (db.execute("SELECT seq FROM sqlite_sequence WHERE name='message'").fetchone() or (0,))[0])

    # ------------------------------------------------------------ templates
    def template(sql, skip, limit=30):
        cur = db.execute(sql)
        names = [d[0] for d in cur.description]
        data = cur.fetchall()
        if len(data) < 5:
            return None
        out = {}
        for i, n in enumerate(names):
            if n in skip:
                continue
            cnt = Counter(r[i] for r in data)
            top, k = cnt.most_common(1)[0]
            if top is not None and (len(cnt) <= limit or k >= 0.5 * len(data)):
                out[n] = top
        return out

    cache = {}

    def tpl_msg(atype, sub, group, fm):
        k = (atype, sub, group, fm)
        if k in cache:
            return cache[k]
        extra = f" AND {SUB[sub]}" if sub in SUB else ""
        join = " JOIN message_media mm ON mm.message_row_id=m._id" if extra else ""
        tries = [f"m.message_type={atype}{extra} AND m.from_me={fm} AND m.chat_row_id {'IN' if group else 'NOT IN'} {GRP}"
                 + (" AND m.sender_jid_row_id>0" if group and not fm else ""),
                 f"m.message_type={atype}{extra} AND m.from_me={fm}", f"m.message_type={atype}{extra}"]
        t = used = None
        for flt in (f" AND m.timestamp>{RECENT_MS}", ""):
            for w in tries:
                used = w
                t = template(f"SELECT m.* FROM message m{join} WHERE {w}{flt} ORDER BY m._id DESC LIMIT 5000", SKIP_MSG)
                if t is not None:
                    break
            if t is not None:
                break
        if t is None:
            if atype == 0:
                raise MergeError("El celular todavía tiene muy pocos mensajes para usarlos de referencia. Usa WhatsApp unos días "
                                 "(envía y recibe textos, fotos, stickers y notas de voz), crea otra copia y repite este paso.")
            t = dict(tpl_msg(0, None, group, fm)); st[f"sin_referencia_tipo_{atype}"] += 1
        elif used == tries[-1] and atype != 0:
            base = tpl_msg(0, None, group, fm)
            for col in ("status", "recipient_count", "broadcast", "origin"):
                if col in base:
                    t[col] = base[col]
                else:
                    t.pop(col, None)
        t.setdefault("sender_jid_row_id", 0)
        cache[k] = t
        return t

    def tpl_mm(atype, sub, mode):
        k = ("mm", atype, sub, mode)
        if k in cache:
            return cache[k]
        extra = f" AND {SUB[sub]}" if sub in SUB else ""
        cond = {"archivo": "mm.transferred=1 AND mm.file_path IS NOT NULL",
                "pendiente": "mm.transferred=0 AND mm.file_path IS NULL AND mm.media_key IS NOT NULL",
                "abierto": "mm.file_path IS NULL AND mm.media_key IS NULL"}[mode]
        t = None
        for c in (f"m.message_type={atype}{extra} AND {cond}", f"m.message_type={atype} AND {cond}", f"m.message_type={atype}",
                  f"m.message_type IN (1,2,3,9,20) AND {cond}"):
            t = template(f"SELECT mm.* FROM message_media mm JOIN message m ON m._id=mm.message_row_id WHERE {c} ORDER BY m._id DESC LIMIT 5000", SKIP_MM)
            if t is not None:
                break
        if t is None:
            raise MergeError("El celular todavía no tiene fotos, stickers ni audios que sirvan de referencia. Envía o recibe "
                             "algunos en WhatsApp, crea otra copia y repite este paso.")
        cache[k] = t
        return t

    def insert(table, row):
        cols = ",".join(f'"{c}"' for c in row)
        return db.execute(f'INSERT INTO "{table}"({cols}) VALUES({",".join("?" * len(row))})', list(row.values())).lastrowid

    # ------------------------------------------------------------ JIDs and chats
    jid_by_raw = {r[0]: r[1] for r in db.execute("SELECT raw_string,_id FROM jid WHERE raw_string IS NOT NULL")}
    chat_by_jid = {r[0]: r[1] for r in db.execute("SELECT jid_row_id,_id FROM chat")}
    srv_type = {}
    for srv, typ, _ in db.execute(f"""SELECT j.server,j.type,COUNT(*) FROM message m JOIN jid j ON m.sender_jid_row_id=j._id
                                      WHERE m.timestamp>{RECENT_MS} GROUP BY 1,2 ORDER BY 3"""):
        srv_type[srv] = typ
    lid_types = Counter(r[0] for r in db.execute("SELECT type FROM jid WHERE server='lid'"))
    if lid_types:
        srv_type.setdefault("lid", lid_types.most_common(1)[0][0])

    def jid_row(rawj):
        if rawj in jid_by_raw:
            return jid_by_raw[rawj]
        user, _, server = rawj.partition("@")
        if server not in srv_type:
            return None
        rid = db.execute("INSERT INTO jid(user,server,agent,device,type,raw_string) VALUES(?,?,0,0,?,?)",
                         (user, server, srv_type[server], rawj)).lastrowid
        jid_by_raw[rawj] = rid; st["jid_nuevos"] += 1
        return rid

    chat_skip = {"_id", "jid_row_id", "subject", "created_timestamp", "sort_timestamp", "account_jid_row_id",
                 "display_message_row_id", "last_message_row_id", "last_read_message_row_id",
                 "last_read_receipt_sent_message_row_id", "last_message_sort_id", "display_message_sort_id",
                 "last_read_message_sort_id", "last_read_receipt_sent_message_sort_id", "unseen_message_count",
                 "unseen_row_count", "archived"}
    # LID one-to-one chats as WhatsApp writes them; a freshly installed phone may have none yet, then any
    # one-to-one chat is used as reference.
    chat_tpl = template("SELECT * FROM chat WHERE hidden=0 AND jid_row_id IN (SELECT _id FROM jid WHERE server='lid') ORDER BY _id DESC", chat_skip) \
        or template("SELECT * FROM chat WHERE hidden=0 AND jid_row_id IN (SELECT _id FROM jid WHERE server IN ('lid','s.whatsapp.net')) ORDER BY _id DESC", chat_skip)
    first_ts = dict(hist.execute("SELECT chat_jid,MIN(ts) FROM message GROUP BY chat_jid"))
    chat_of, new_chats = {}, set()

    def chat_for(cj):
        if cj in chat_of:
            return chat_of[cj]
        res = None
        for c in (_norm(cj), _norm(conv.get(cj)), lid2pn.get(cj)):
            if c and c in jid_by_raw and jid_by_raw[c] in chat_by_jid:
                res = chat_by_jid[jid_by_raw[c]]; break
        if res is None and cj.endswith("@lid") and chat_tpl is not None and "lid" in srv_type:
            jr = jid_row(cj); t0 = (first_ts.get(cj) or 0) * 1000
            row = dict(chat_tpl); row.update({"jid_row_id": jr, "account_jid_row_id": jr, "created_timestamp": t0, "sort_timestamp": t0,
                                              "hidden": 0, "archived": 0, "unseen_message_count": 0, "unseen_row_count": 0})
            res = insert("chat", row); chat_by_jid[jr] = res; new_chats.add(res); st["chats_nuevos"] += 1
        chat_of[cj] = res
        return res

    # ------------------------------------------------------------ media staging
    counter = Counter()

    def stage(kind, ts, fm, mime, src: Path, doc_name):
        d = datetime.fromtimestamp(ts)
        folder, prefix, sent = FOLDERS[kind]
        folder = folder.format(week=f"{d.isocalendar()[0]}{d.isocalendar()[1]:02d}")
        if sent and fm:
            folder += "/Sent"
        if kind == "document":
            stem, ext = os.path.splitext((doc_name or src.name).replace("/", "_").replace("\\", "_"))
            counter["DOC"] += 1
            name = f"{stem[:80]}-WA{9000 + counter['DOC']:04d}{ext or src.suffix}"
        else:
            ext = "." + media.extension(mime, "ptt" if kind == "ptt" else kind)
            day = d.strftime("%Y%m%d"); counter[(prefix, day)] += 1
            name = f"{prefix}-{day}-WA{9000 + counter[(prefix, day)]:04d}{ext}"
        dst = media_out / folder / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        return f"Media/{folder}/{name}", dst.stat().st_size

    # ------------------------------------------------------------ 2. insertion
    keys = {k for (k,) in db.execute("SELECT key_id FROM message")}
    recipients = defaultdict(Counter)
    for ch, f_, rc in db.execute(f"SELECT chat_row_id,from_me,recipient_count FROM message WHERE timestamp>{RECENT_MS} AND recipient_count IS NOT NULL"):
        recipients[(ch, f_)][rc] += 1
    tmp0 = max_id0 + 10_000_000
    nxt = tmp0
    quotes, new_ids = [], []
    has_thumbs = bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='media_hash_thumbnail'").fetchone())
    total = len(rows)
    for n, (mid, cj, key, ts, snd, fm, typ, txt, m) in enumerate(rows, 1):
        if n % 20000 == 0:
            log(f"Procesando mensajes de la computadora: {n:,} de {total:,}…")
        if not key: om["sin_identificador"] += 1; continue
        if key in keys: om["ya_en_el_celular"] += 1; continue
        if ts is None or ts < seam: om["anteriores_al_inicio"] += 1; continue
        if typ not in INCORP: om[f"tipo_{typ}"] += 1; continue
        if typ == "chat" and not txt: om["texto_vacio"] += 1; continue
        if not cj: om["sin_chat"] += 1; continue
        srv = cj.rsplit("@", 1)[-1]
        if srv in ("broadcast", "newsletter"): om[f"chat_{srv}"] += 1; continue
        group = srv == "g.us"; fm = 1 if fm else 0; sender = 0
        if group and not fm:
            s = _norm(snd)
            if not s or s.endswith("@g.us"): om["grupo_sin_remitente"] += 1; continue
            sender = jid_row(s)
            if not sender: om["remitente_no_reconocido"] += 1; continue
        chat = chat_for(cj)
        if chat is None: om["chat_sin_correspondencia"] += 1; continue
        mm = None; extra = []; text = txt; kind = typ; sub = None
        if typ == "sticker" and (m.get("mimetype") == "application/was" or m.get("isLottie")):
            atype, text = 0, "🏷️ Sticker animado"; st["stickers_animados_como_texto"] += 1
        elif typ in ("image", "video", "ptt", "audio", "document", "sticker", "ptv"):
            if typ == "video" and m.get("isGif"):
                kind = "gif"
            once = bool(m.get("isViewOnce")) and typ in ("image", "video", "ptt", "audio")
            fh = media.b64(m.get("filehash"))
            src = files.get(fh.hex()) if len(fh) == 32 else None
            if once:
                atype, mode = {"image": 42, "video": 43, "ptt": 82, "audio": 82}[typ], "abierto"
            else:
                atype = {"image": 1, "video": 3, "gif": 13, "ptt": 2, "audio": 2, "document": 9, "sticker": 20, "ptv": 81}[kind]
                sub = kind if kind in ("ptt", "audio") else None
                mode = "archivo" if src and src.is_file() else "pendiente"
            mm = dict(tpl_mm(atype, sub, mode))
            mime = m.get("mimetype") if isinstance(m.get("mimetype"), str) else None
            mime = mime or {"ptt": "audio/ogg; codecs=opus", "audio": "audio/mpeg", "image": "image/jpeg", "video": "video/mp4",
                            "gif": "video/mp4", "ptv": "video/mp4", "sticker": "image/webp", "document": "application/octet-stream"}[kind]
            mm["mime_type"] = mime
            if not once:
                size = m.get("size")
                mm.update({"media_key": media.b64(m.get("mediaKey")) or None,
                           "media_key_timestamp": int(m["mediaKeyTimestamp"]) if m.get("mediaKeyTimestamp") else None,
                           "direct_path": m.get("directPath"), "message_url": m.get("deprecatedMms3Url"),
                           "file_hash": m.get("filehash"), "enc_file_hash": m.get("encFilehash"),
                           "file_length": int(size) if size else None,
                           "width": int(m["width"]) if m.get("width") else None, "height": int(m["height"]) if m.get("height") else None,
                           "transferred": 0, "file_path": None, "file_size": 0})
                if m.get("duration"):
                    try:
                        mm["media_duration"] = int(float(m["duration"]))
                    except (TypeError, ValueError):
                        pass
                if typ == "document":
                    fn = m.get("filename") if isinstance(m.get("filename"), str) else None
                    mm["media_name"] = fn; mm["page_count"] = int(m.get("pageCount") or 0)
                    if text and fn and (text == fn or text.startswith(fn + "\n")):
                        text = text[len(fn):].lstrip("\n") or None
                if typ == "sticker":
                    mm["is_animated_sticker"] = 1 if m.get("isAnimated") else 0
                sl = m.get("scanLengths")
                if isinstance(sl, list) and sl and isinstance(sl[0], (int, float)):
                    mm["first_scan_length"] = int(sl[0])
                ss = media.b64((m.get("scansSidecar") or {}).get("b64") if isinstance(m.get("scansSidecar"), dict) else m.get("scansSidecar"))
                if len(ss) >= 10:
                    mm["first_scan_sidecar"] = ss[:10]
                if mm.get("width") and mm.get("height"):
                    mm["thumbnail_height_width_ratio"] = mm["height"] / mm["width"]
                if kind == "video" and m.get("streamingSidecar"):
                    mm["has_streaming_sidecar"] = 1
                if mode == "archivo":
                    rel, real = stage(kind, ts, fm, mime, src, mm.get("media_name"))
                    mm.update({"transferred": 1, "file_path": rel, "file_size": real, "media_job_uuid": str(uuid.uuid4())})
                    mm["file_length"] = mm.get("file_length") or real
                    if kind == "image" and has_thumbs and m.get("filehash"):
                        png = media.thumbnail_png(src.read_bytes())
                        if png:
                            db.execute("INSERT OR IGNORE INTO media_hash_thumbnail(media_hash,thumbnail) VALUES(?,?)", (m["filehash"], png))
                    st[f"con_archivo_{kind}"] += 1
                else:
                    st[f"sin_archivo_{kind}"] += 1
            else:
                st[f"ver_una_vez_{typ}"] += 1
            if typ in ("sticker", "ptt", "audio", "ptv") or once:
                text = None
        elif typ == "revoked":
            atype = 15
            extra.append(("message_revoked", {"revoked_key_id": _key_of(m.get("protocolMessageKey")) or key,
                                              "admin_jid_row_id": None, "revoke_timestamp": None}))
            text = None
        elif typ == "vcard":
            name = m.get("vcardFormattedName") if isinstance(m.get("vcardFormattedName"), str) else None
            waids = [w.split("@")[0] for w in (m.get("vcardWAids") or []) if isinstance(w, str) and w.split("@")[0].isdigit()]
            if name and waids:
                atype = 4
                lines = ["BEGIN:VCARD", "VERSION:3.0", f"N:;{name};;;", f"FN:{name}"]
                for i, w in enumerate(waids, 1):
                    lines += [f"item{i}.TEL;waid={w}:+{w}", f"item{i}.X-ABLabel:Celular"]
                lines.append("END:VCARD")
                extra.append(("message_vcard", {"vcard": "\n".join(lines)}))
                for w in waids:
                    if (jr := jid_by_raw.get(f"{w}@s.whatsapp.net")):
                        extra.append(("message_vcard_jid", {"vcard_jid_row_id": jr}))
                text = name
            else:
                atype, text = 0, "👤 Contacto" + (f": {name}" if name else "")
        elif typ in ETQ:
            atype, text = 0, ETQ[typ] + (f": {txt}" if txt else "")
        else:
            atype = 0
        t = tpl_msg(atype, sub, 1 if group else 0, fm)
        row = dict(t)
        row.update({"_id": nxt, "sort_id": nxt, "chat_row_id": chat, "from_me": fm, "key_id": key, "sender_jid_row_id": sender,
                    "timestamp": ts * 1000, "received_timestamp": ts * 1000, "message_type": atype, "text_data": text,
                    "starred": 0, "lookup_tables": 0})
        if atype != 0:
            for col, val in tpl_msg(0, None, 1 if group else 0, fm).items():
                if row.get(col) is None and col != "text_data":
                    row[col] = val
        rc = recipients.get((chat, fm))
        row["recipient_count"] = rc.most_common(1)[0][0] if rc else (row.get("recipient_count") if group else 0) or 0
        insert("message", row)
        if mm is not None:
            mm.update({"message_row_id": nxt, "chat_row_id": chat})
            insert("message_media", mm)
        vrow = None
        for table, r in extra:
            r = dict(r)
            if table == "message_vcard_jid":
                r.update({"vcard_row_id": vrow, "message_row_id": nxt})
            else:
                r["message_row_id"] = nxt
            rid = insert(table, r)
            if table == "message_vcard":
                vrow = rid
        if m.get("quotedStanzaID"):
            quotes.append((nxt, chat, m["quotedStanzaID"], m.get("quotedRemoteJid")))
        keys.add(key); new_ids.append(nxt); nxt += 1
        st["insertados"] += 1; st[f"tipo_android_{atype}"] += 1

    if not new_ids and not remove:
        db.close()
        return dict(estadisticas=dict(st), omitidos=dict(om), insertados=0)

    # ------------------------------------------------------------ 2b. replies
    q_tpl = template("SELECT q.* FROM message_quoted q JOIN message m ON m._id=q.message_row_id ORDER BY q.message_row_id DESC LIMIT 5000",
                     {"message_row_id", "chat_row_id", "parent_message_chat_row_id", "from_me", "sender_jid_row_id", "key_id",
                      "timestamp", "message_type", "text_data", "origin", "lookup_tables"}) or {}
    qm_tpl = template("SELECT * FROM message_quoted_media ORDER BY message_row_id DESC LIMIT 5000",
                      {"message_row_id", "media_job_uuid", "transferred", "file_path", "file_size", "media_key", "media_key_timestamp",
                       "width", "height", "direct_path", "message_url", "mime_type", "file_length", "media_name", "file_hash",
                       "media_duration", "page_count", "enc_file_hash", "thumbnail", "media_caption", "accessibility_label"}) or {}
    copy_cols = ["transferred", "file_path", "file_size", "media_key", "media_key_timestamp", "width", "height", "direct_path",
                 "message_url", "mime_type", "file_length", "media_name", "file_hash", "media_duration", "page_count", "enc_file_hash"]
    wanted = {q for _, _, q, _ in quotes}
    by_qkey = defaultdict(list)
    for r in db.execute("SELECT key_id,_id,chat_row_id,from_me,sender_jid_row_id,timestamp,message_type,text_data,origin,lookup_tables FROM message"):
        if r[0] in wanted:
            by_qkey[r[0]].append(r[1:])
    for rid, chat, qkey, qremote in quotes:
        cands = [x for x in by_qkey.get(qkey, []) if x[0] != rid]
        if not cands:
            st["citas_sin_original"] += 1; continue
        target = None
        if isinstance(qremote, str):
            for c in (_norm(qremote), _norm(conv.get(qremote)), lid2pn.get(qremote)):
                if c and c in jid_by_raw and jid_by_raw[c] in chat_by_jid:
                    target = chat_by_jid[jid_by_raw[c]]; break
        qid, qchat, qfm, qsender, qts, qtype, qtext, qorigin, qlt = next((x for x in cands if x[1] == (target or chat)), cands[0])
        row = dict(q_tpl)
        row.update({"message_row_id": rid, "chat_row_id": chat, "parent_message_chat_row_id": qchat, "from_me": qfm,
                    "sender_jid_row_id": qsender if qsender is not None else 0, "key_id": qkey, "timestamp": qts,
                    "message_type": qtype, "text_data": qtext, "origin": qorigin, "lookup_tables": (qlt or 0) & ~2})
        insert("message_quoted", row)
        mmq = db.execute(f"SELECT {','.join(copy_cols)} FROM message_media WHERE message_row_id=?", (qid,)).fetchone()
        if mmq:
            r2 = dict(qm_tpl); r2.update(dict(zip(copy_cols, mmq))); r2["message_row_id"] = rid
            th = db.execute("SELECT thumbnail FROM media_hash_thumbnail WHERE media_hash=?", (r2.get("file_hash"),)).fetchone() if has_thumbs else None
            r2["thumbnail"] = th[0] if th else None
            insert("message_quoted_media", r2)
        db.execute("UPDATE message SET lookup_tables=COALESCE(lookup_tables,0)|2 WHERE _id=?", (rid,))
        st["citas"] += 1

    # ------------------------------------------------------------ 3. renumber the block after the seam
    touched = {r[0] for r in db.execute(f"SELECT DISTINCT chat_row_id FROM message WHERE _id>={tmp0}")}
    mapped = 0
    if touched:
        marks = ",".join(map(str, touched))
        block = db.execute(f"SELECT _id FROM message WHERE chat_row_id IN ({marks}) AND (_id>={tmp0} OR timestamp>=?) ORDER BY timestamp,_id",
                           (seam * 1000,)).fetchall()
        st["mensajes_del_celular_reordenados"] = sum(1 for (i,) in block if i < tmp0)
        refs = []
        for t in tables():
            for col in [x[1] for x in db.execute(f'PRAGMA table_info("{t}")')]:
                if col == "message_row_id" or col.endswith("_message_row_id") or (t, col) in {
                        ("played_self_receipt", "message_id"), ("bot_message_sharing_info", "message_id"),
                        ("ai_thread_info", "last_thread_messages_row_id")}:
                    refs.append((t, col))
        db.execute("CREATE TEMP TABLE _map(old INTEGER PRIMARY KEY, new INTEGER)")
        db.executemany("INSERT INTO _map VALUES(?,?)", [(old, max_id0 + 1 + i) for i, (old,) in enumerate(block)])
        for t, col in refs:
            db.execute(f'UPDATE "{t}" SET "{col}"=(SELECT new FROM _map WHERE old="{t}"."{col}") WHERE "{col}" IN (SELECT old FROM _map)')
        if db.execute("SELECT COUNT(*) FROM message WHERE _id<0").fetchone()[0]:
            raise MergeError("La base tiene identificadores negativos; no se puede reordenar.")
        db.execute("UPDATE message SET _id=-_id WHERE _id IN (SELECT old FROM _map)")
        db.execute("UPDATE message SET _id=(SELECT new FROM _map WHERE old=-message._id) WHERE _id<0")
        db.execute("UPDATE message SET sort_id=_id WHERE _id>?", (max_id0,))
        for col in ("last_read_message", "display_message", "last_message", "last_read_receipt_sent_message"):
            db.execute(f"UPDATE chat SET {col}_sort_id=(SELECT sort_id FROM message WHERE _id=chat.{col}_row_id) WHERE {col}_row_id IN (SELECT new FROM _map)")
        for c in touched:
            vis = db.execute("SELECT _id,sort_id,timestamp FROM message WHERE chat_row_id=? AND message_type NOT IN (7,11) ORDER BY sort_id DESC LIMIT 1", (c,)).fetchone()
            last = db.execute("SELECT _id,sort_id,timestamp FROM message WHERE chat_row_id=? ORDER BY sort_id DESC LIMIT 1", (c,)).fetchone()
            cur = db.execute("SELECT last_message_row_id,unseen_message_count FROM chat WHERE _id=?", (c,)).fetchone()
            vis = vis or last
            if c in new_chats or not cur[0] or vis[0] > (cur[0] or 0) or not db.execute("SELECT 1 FROM message WHERE _id=?", (cur[0],)).fetchone():
                db.execute("""UPDATE chat SET last_message_row_id=?, last_message_sort_id=?, display_message_row_id=?, display_message_sort_id=?,
                              sort_timestamp=MAX(COALESCE(sort_timestamp,0),?) WHERE _id=?""", (vis[0], vis[1], vis[0], vis[1], vis[2], c))
            if c in new_chats or not (cur[1] or 0):
                db.execute("""UPDATE chat SET last_read_message_row_id=?, last_read_message_sort_id=?, last_read_receipt_sent_message_row_id=?,
                              last_read_receipt_sent_message_sort_id=? WHERE _id=?""", (last[0], last[1], last[0], last[1], c))
        for t in ("message", "jid", "chat", "message_vcard", "message_vcard_jid"):
            if db.execute("SELECT 1 FROM sqlite_sequence WHERE name=?", (t,)).fetchone():
                db.execute(f'UPDATE sqlite_sequence SET seq=(SELECT MAX(_id) FROM "{t}") WHERE name=?', (t,))
    db.commit()

    # ------------------------------------------------------------ 4. checks
    v = {}
    v["integrity_check"] = db.execute("PRAGMA integrity_check").fetchone()[0]
    v["claves_repetidas"] = db.execute("SELECT COUNT(*) FROM (SELECT key_id,chat_row_id,from_me FROM message GROUP BY 1,2,3 HAVING COUNT(*)>1)").fetchone()[0]
    mx = db.execute("SELECT MAX(_id),MAX(sort_id) FROM message").fetchone()
    v["orden_coherente"] = mx[0] == mx[1]
    seq = db.execute(f"SELECT chat_row_id,timestamp FROM message WHERE _id>{max_id0} ORDER BY chat_row_id,_id").fetchall()
    v["desordenes"] = sum(1 for i in range(1, len(seq)) if seq[i][0] == seq[i - 1][0] and seq[i][1] < seq[i - 1][1])
    v["adjuntos_sin_fila"] = db.execute("SELECT COUNT(*) FROM message m LEFT JOIN message_media mm ON mm.message_row_id=m._id WHERE m._id>? "
                                        "AND m.message_type IN (1,2,3,9,13,20,42,43,81,82) AND mm.message_row_id IS NULL", (max_id0,)).fetchone()[0]
    v["rutas_sin_archivo"] = sum(1 for (p,) in db.execute("SELECT file_path FROM message_media mm JOIN message m ON m._id=mm.message_row_id "
                                                         "WHERE m._id>? AND file_path IS NOT NULL", (max_id0,)) if not (media_out / p[len("Media/"):]).is_file())
    v["remitentes_sin_jid"] = db.execute("SELECT COUNT(*) FROM message m LEFT JOIN jid j ON m.sender_jid_row_id=j._id WHERE m.sender_jid_row_id>0 AND j._id IS NULL").fetchone()[0]
    v["mensajes_final"] = db.execute("SELECT COUNT(*) FROM message").fetchone()[0]
    db.close()
    ok = v["integrity_check"] == "ok" and not v["claves_repetidas"] and v["orden_coherente"] and not v["desordenes"] \
        and not v["adjuntos_sin_fila"] and not v["rutas_sin_archivo"] and not v["remitentes_sin_jid"]
    if not ok:
        raise MergeError(f"Las comprobaciones de la base combinada fallaron: {v}")
    return dict(estadisticas=dict(st), omitidos=dict(om), comprobaciones=v, inicio=datetime.fromtimestamp(seam).strftime("%Y-%m-%d") if seam else None)
