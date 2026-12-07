"""From the phone's backup + the computer's history to a combined backup ready to restore on Android."""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path

from . import android_merge, crypt15


def _content_signature(db_path: Path, keys: set[str]) -> tuple[int, str]:
    con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    h = hashlib.sha256(); n = 0
    for row in con.execute("SELECT key_id,chat_row_id,from_me,timestamp,COALESCE(text_data,''),message_type,sender_jid_row_id,status "
                           "FROM message ORDER BY key_id,chat_row_id,from_me"):
        if row[0] in keys:
            h.update(repr(row).encode()); n += 1
    con.close()
    return n, h.hexdigest()


def build(backup_file: Path, key_text: str, work: Path, out_root: Path, log=print) -> dict:
    root = crypt15.parse_key(key_text)
    out = out_root / datetime.now().strftime("celular_%Y-%m-%d_%H%M%S")
    tmp = out / ".trabajo"
    tmp.mkdir(parents=True)
    try:
        log("Abriendo la copia del celular con la clave…")
        sqlite_bytes, level, ref = crypt15.decrypt_to_sqlite(backup_file.read_bytes(), root)
        base = tmp / "celular.db"
        base.write_bytes(sqlite_bytes); del sqlite_bytes
        con = sqlite3.connect(base.resolve().as_uri() + "?mode=ro", uri=True)
        if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise crypt15.Crypt15Error("La base del celular no pasó la comprobación de integridad.")
        before = con.execute("SELECT COUNT(*) FROM message").fetchone()[0]
        keep = {k for (k,) in con.execute("SELECT key_id FROM message WHERE NOT (message_type=11 AND text_data IS NULL)")}
        con.close()
        log(f"Copia del celular abierta: {before:,} mensajes (WhatsApp {ref.app_version}).")
        sig_before = _content_signature(base, keep)
        combined = tmp / "combinada.db"
        report = android_merge.merge(base, work, combined, out / "Media", log)
        sig_after = _content_signature(combined, keep)
        if sig_before != sig_after:
            raise android_merge.MergeError("Algún mensaje del celular cambió durante la combinación; no se genera la copia.")
        log("Los mensajes que ya tenía el celular quedaron idénticos.")
        data = combined.read_bytes()
        enc = crypt15.encrypt_like(ref, data, root, level)
        target = out / "msgstore.db.crypt15"
        target.write_bytes(enc)
        check, _, _ = crypt15.decrypt_to_sqlite(target.read_bytes(), root)
        if hashlib.sha256(check).digest() != hashlib.sha256(data).digest():
            raise crypt15.Crypt15Error("La copia cifrada no se pudo verificar.")
        del check, data, enc
        log("Copia combinada cifrada y verificada.")
        media_files = [p for p in (out / "Media").rglob("*") if p.is_file()] if (out / "Media").exists() else []
        if media_files:
            with zipfile.ZipFile(out / "Media.zip", "w", zipfile.ZIP_STORED) as z:
                for p in media_files:
                    z.write(p, p.relative_to(out).as_posix())
        report.update(archivo=str(target), bytes=target.stat().st_size, mensajes_antes=before,
                      archivos_media=len(media_files), media_bytes=sum(p.stat().st_size for p in media_files),
                      version_whatsapp=ref.app_version)
        (out / "informe.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        (out / "INSTRUCCIONES.html").write_text(instructions(report), encoding="utf-8")
        return dict(report, carpeta=str(out))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def instructions(r: dict) -> str:
    media_step = ("<li><b>Fotos y archivos.</b> Copia la carpeta <code>Media</code> de esta carpeta dentro de "
                  "<code>Android/media/com.whatsapp/WhatsApp/</code> del celular (con cable USB, Windows te pedirá combinar carpetas: "
                  "di que sí). Si no tienes cable, sube <code>Media.zip</code> a la nube, descárgalo en el celular y extráelo en esa misma "
                  "carpeta.</li>") if r.get("archivos_media") else ""
    return f"""<!doctype html><html lang="es"><meta charset="utf-8"><title>Cómo restaurar en el celular</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:760px;margin:24px auto;padding:0 16px}}code{{background:#eef3f0;padding:1px 5px;border-radius:4px}}li{{margin:8px 0}}</style>
<h1>Restaurar la copia combinada en el celular</h1>
<p>Archivo: <code>msgstore.db.crypt15</code> ({r.get('bytes', 0):,} bytes). Mensajes nuevos incorporados: {r['estadisticas'].get('insertados', 0):,}.</p>
<ol>
<li><b>Plan B.</b> En el celular, con la app Archivos, copia <code>Android/media/com.whatsapp/WhatsApp/Databases/msgstore.db.crypt15</code> a Descargas
con otro nombre, y la carpeta <code>Media</code> a Descargas. Con eso puedes volver a como estabas.</li>
<li>En WhatsApp: <i>Ajustes → Chats → Copia de seguridad</i>. La copia en Google debe estar en <b>Nunca</b>.</li>
<li><b>Desinstala WhatsApp.</b></li>
<li>Crea (si faltan) las carpetas <code>Android/media/com.whatsapp/WhatsApp/Databases</code> y pon ahí el
<code>msgstore.db.crypt15</code> de esta carpeta, con ese nombre exacto.</li>
<li>Vuelve a poner tu carpeta <code>Media</code> del respaldo dentro de <code>Android/media/com.whatsapp/WhatsApp/</code>.</li>
{media_step}
<li>Instala WhatsApp, verifica tu número, escribe la <b>clave de 64 dígitos</b> y toca <b>Restaurar</b>.</li>
<li>Comprueba un chat reciente y otro antiguo. Si algo falla, usa el plan B del paso 1.</li>
</ol></html>"""
