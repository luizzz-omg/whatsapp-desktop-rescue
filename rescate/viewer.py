"""Offline HTML viewer of the consolidated history (works from a folder or a ZIP, no internet needed)."""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import zipfile
from datetime import datetime
from html import escape
from pathlib import Path

LABELS = {"chat": "Texto", "image": "Foto", "sticker": "Sticker", "video": "Video", "ptv": "Video circular",
          "audio": "Audio", "ptt": "Nota de voz", "document": "Documento", "location": "Ubicación",
          "revoked": "Mensaje eliminado", "ciphertext": "Mensaje en espera", "call_log": "Llamada",
          "gp2": "Actividad del grupo", "notification_template": "Aviso", "album": "Álbum", "vcard": "Contacto",
          "multi_vcard": "Contactos", "poll_creation": "Encuesta", "e2e_notification": "Aviso de cifrado"}
MEDIA = {"image", "sticker", "video", "ptv", "audio", "ptt", "document"}

CSS = """:root{--bg:#f5f7f6;--card:#fff;--ink:#17201c;--muted:#5c6a64;--accent:#1f7a55;--me:#dcf5e7;--line:#dfe6e2}
@media (prefers-color-scheme:dark){:root{--bg:#0f1513;--card:#18211d;--ink:#e6efe9;--muted:#9aaba3;--accent:#5fd39c;--me:#1d3a2c;--line:#26332d}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,Segoe UI,sans-serif}
main{max-width:860px;margin:0 auto;padding:16px}a{color:var(--accent)}nav{display:flex;gap:14px;flex-wrap:wrap;margin-bottom:10px}
input[type=search]{width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--ink);margin:8px 0 14px}
ul.lista{list-style:none;padding:0;margin:0}ul.lista li{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin:6px 0;display:flex;justify-content:space-between;gap:10px}
small{color:var(--muted)}article{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:8px 12px;margin:8px 0;max-width:88%}
article.yo{margin-left:auto;background:var(--me)}article header{display:flex;justify-content:space-between;gap:10px;font-size:12px;color:var(--muted)}
.texto{white-space:pre-wrap;word-break:break-word}img,video{max-width:100%;max-height:360px;border-radius:8px;display:block;margin-top:6px}
audio{width:100%;margin-top:6px}.nota{color:var(--muted);font-size:13px;font-style:italic}.cita{border-left:3px solid var(--accent);padding-left:8px;margin:4px 0;color:var(--muted);font-size:13px}
.galeria{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}.galeria div{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:6px;overflow:hidden}
[hidden]{display:none!important}"""

JS = """document.addEventListener('input',e=>{if(!e.target.matches('[data-buscar]'))return;const q=e.target.value.toLowerCase();
document.querySelectorAll('[data-filtrar]').forEach(n=>{n.hidden=q&&!n.textContent.toLowerCase().includes(q)})});"""


def _page(title: str, body: str, depth: int = 0) -> str:
    up = "../" * depth
    return (f'<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'self\'; script-src \'self\'; img-src \'self\'; media-src \'self\'">'
            f'<title>{escape(title)}</title><link rel="stylesheet" href="{up}estilo.css"><script src="{up}buscar.js" defer></script></head>'
            f'<body><main>{body}</main></body></html>')


def _when(ts) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else ""
    except (OverflowError, OSError, ValueError):
        return ""


def _anchor(mid: str) -> str:
    return "m" + hashlib.sha256(mid.encode()).hexdigest()[:16]


def _media(path: str, typ: str, up: str) -> str:
    p = escape(up + path, quote=True)
    if typ in ("image", "sticker") and not path.endswith(".heic"):
        return f'<a href="{p}"><img src="{p}" loading="lazy" alt=""></a>'
    if typ in ("video", "ptv"):
        return f'<video controls preload="none" src="{p}"></video>'
    if typ in ("audio", "ptt"):
        return f'<audio controls preload="none" src="{p}"></audio>'
    return f'<p><a href="{p}">Abrir archivo</a></p>'


def build(work: Path, log=print) -> Path:
    con = sqlite3.connect((work / "historial.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
    out = work / "visor"
    if out.exists():
        shutil.rmtree(out)
    (out / "chats").mkdir(parents=True)
    (out / "estilo.css").write_text(CSS, encoding="utf-8"); (out / "buscar.js").write_text(JS, encoding="utf-8")
    files = dict(con.execute("SELECT sha256,path FROM file"))
    titles = dict(con.execute("SELECT jid,title FROM conversation"))
    chats = con.execute("SELECT chat_jid,COUNT(*),MAX(ts) FROM message WHERE chat_jid IS NOT NULL GROUP BY chat_jid ORDER BY MAX(ts) DESC").fetchall()
    by_stanza = {}
    items = []
    for n, (jid, count, last) in enumerate(chats, 1):
        name = titles.get(jid) or jid
        rel = f"chats/chat-{n:04}.html"
        items.append(f'<li data-filtrar><a href="{rel}"><strong>{escape(name)}</strong></a><small>{count:,} · {_when(last)[:10]}</small></li>')
        arts = []
        for mid, stanza, fm, sender, ts, typ, text, meta, fsha in con.execute(
                "SELECT id,stanza_id,from_me,sender_jid,ts,type,text,meta,file_sha FROM message WHERE chat_jid=? ORDER BY ts,id", (jid,)):
            m = json.loads(meta) if meta else {}
            body = ""
            if m.get("quotedStanzaID") and m["quotedStanzaID"] in by_stanza:
                body += f'<div class="cita">{escape(by_stanza[m["quotedStanzaID"]][:160])}</div>'
            if text:
                body += f'<div class="texto">{escape(text)}</div>'
            if fsha and fsha in files:
                body += _media(files[fsha], typ, "../../")
            elif typ in MEDIA:
                body += '<p class="nota">El archivo no estaba guardado en la computadora.</p>'
            elif typ == "revoked":
                body += '<p class="nota">Se eliminó este mensaje.</p>'
            if stanza:
                by_stanza[stanza] = text or LABELS.get(typ, typ)
            who = "Tú" if fm == 1 else (titles.get(sender) or sender or "")
            arts.append(f'<article id="{_anchor(mid)}" class="{"yo" if fm == 1 else ""}" data-filtrar><header><strong>{escape(who)}</strong>'
                        f'<span>{escape(LABELS.get(typ, typ))} · {_when(ts)}</span></header>{body}</article>')
        (out / rel).write_text(_page(name, f'<nav><a href="../ABRIR.html">← Conversaciones</a><a href="../multimedia.html">Multimedia</a></nav>'
                                           f'<h1>{escape(name)}</h1><p><small>{count:,} mensajes</small></p>'
                                           '<input data-buscar type="search" placeholder="Buscar en el chat">' + "".join(arts), depth=1),
                               encoding="utf-8")
    gal = []
    for sha, path, mime in con.execute("SELECT sha256,path,mime FROM file ORDER BY rowid"):
        t = "image" if (mime or "").startswith("image") or path.endswith((".jpg", ".png", ".webp")) else \
            "video" if (mime or "").startswith("video") or path.endswith(".mp4") else \
            "audio" if (mime or "").startswith("audio") or path.endswith((".opus", ".ogg", ".mp3", ".m4a")) else "document"
        gal.append(f'<div data-filtrar>{_media(path, t, "../")}<small>{escape(path.rsplit("/", 1)[-1])}</small></div>')
    (out / "multimedia.html").write_text(_page("Multimedia", '<nav><a href="ABRIR.html">← Conversaciones</a></nav><h1>Multimedia</h1>'
                                                             f'<p><small>{len(gal):,} archivos</small></p><input data-buscar type="search" placeholder="Buscar archivo">'
                                                             f'<div class="galeria">{"".join(gal)}</div>'), encoding="utf-8")
    total = con.execute("SELECT COUNT(*) FROM message").fetchone()[0]
    caps = con.execute("SELECT name FROM capture ORDER BY name").fetchall()
    (out / "ABRIR.html").write_text(_page("Mis chats de WhatsApp",
        '<nav><a href="multimedia.html">Multimedia →</a></nav><h1>Mis chats de WhatsApp</h1>'
        f'<p><small>{len(chats):,} conversaciones · {total:,} mensajes · {len(files):,} archivos · copias: {", ".join(c[0] for c in caps)}</small></p>'
        '<input data-buscar type="search" placeholder="Buscar conversación"><ul class="lista">' + "".join(items) + "</ul>"), encoding="utf-8")
    con.close()
    log(f"Visor generado: {len(chats):,} conversaciones.")
    return out / "ABRIR.html"


def make_zip(work: Path, dest: Path) -> Path:
    with zipfile.ZipFile(dest, "w") as z:
        for base in ("visor", "archivos"):
            for p in sorted((work / base).rglob("*")):
                if p.is_file():
                    comp = zipfile.ZIP_STORED if p.suffix.lower() in (".jpg", ".webp", ".mp4", ".opus", ".ogg", ".png", ".mp3", ".m4a") else zipfile.ZIP_DEFLATED
                    z.write(p, p.relative_to(work).as_posix(), compress_type=comp)
    return dest
