"""Local web interface (http://127.0.0.1:<port>). Only listens on this computer.

Every API call must carry the session token shown in the page, and the Host header must be localhost, so other
websites cannot drive the tool from the browser. The backup key is only kept in memory while combining.
"""
from __future__ import annotations

import json
import mimetypes
import os
import secrets
import socket
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__, android, capture, history, viewer

STATIC = Path(__file__).resolve().parent / "static"
CONFIG = Path.home() / ".whatsapp-desktop-rescue.json"
TOKEN = secrets.token_urlsafe(24)


def default_work() -> Path:
    docs = Path.home() / "Documents"
    return (docs if docs.is_dir() else Path.home()) / "WhatsApp-Rescate"


def load_config() -> dict:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict) -> None:
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")


def work_dir() -> Path:
    return Path(os.environ.get("RESCATE_CARPETA") or load_config().get("carpeta") or default_work())


class Job:
    def __init__(self, name: str, fn, *args):
        self.name, self.state, self.log, self.result, self.error, self.progress = name, "en curso", [], None, None, None
        self.thread = threading.Thread(target=self._run, args=(fn, args), daemon=True)

    def write(self, msg):
        if msg:
            self.log.append(str(msg))

    def _run(self, fn, args):
        try:
            self.result = fn(self, *args)
            self.state = "terminado"
        except Exception as e:  # shown to the user, details in the console
            traceback.print_exc()
            self.error = str(e) or type(e).__name__
            self.state = "error"

    def public(self) -> dict:
        return {"nombre": self.name, "estado": self.state, "registro": self.log[-400:], "resultado": self.result,
                "error": self.error, "progreso": self.progress}


JOB: Job | None = None
LOCK = threading.Lock()


def start_job(name, fn, *args) -> Job:
    global JOB
    with LOCK:
        if JOB and JOB.state == "en curso":
            raise RuntimeError("Ya hay un proceso en curso. Espera a que termine.")
        JOB = Job(name, fn, *args)
        JOB.thread.start()
        return JOB


# ---------------------------------------------------------------- tasks
def task_capture(job: Job, package: str | None, folder: str | None):
    work = work_dir()
    dest = work / "copias"
    dest.mkdir(parents=True, exist_ok=True)
    if folder:
        job.write(f"Usando la copia del paquete en: {folder}")
        cap = capture.capture_from_folder(Path(folder), dest, log=job.write)
    else:
        pkgs = [Path(package)] if package else capture.find_packages()
        if not pkgs:
            raise RuntimeError("No se encontró WhatsApp Desktop (versión de Microsoft Store) en este usuario de Windows.")
        job.write("Copiando los datos de WhatsApp Desktop (solo lectura)…")
        cap = capture.capture(pkgs[0], dest, log=job.write)
    job.write("La copia ya está guardada a salvo. Ahora se leen los chats…")
    try:
        res = history.process_capture(cap, work, log=job.write)
        viewer.build(work, log=job.write)
    except Exception as e:
        raise RuntimeError(f"La copia quedó guardada en {cap}, pero su lectura falló ({e}). "
                           "Puedes reintentar con «Volver a leer las copias guardadas».") from e
    return dict(res, visor="/visor/visor/ABRIR.html")


def saved_captures(work: Path) -> list[Path]:
    base = work / "copias"
    return sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")) if base.is_dir() else []


def task_reprocess(job: Job):
    work = work_dir()
    caps = saved_captures(work)
    if not caps:
        raise RuntimeError("No hay copias guardadas en la carpeta de trabajo.")
    res = {}
    for cap in caps:
        job.write(f"Leyendo la copia {cap.name}…")
        try:
            res = history.process_capture(cap, work, log=job.write)
        except Exception as e:
            job.write(f"No se pudo leer {cap.name}: {e}")
    viewer.build(work, log=job.write)
    return dict(res, visor="/visor/visor/ABRIR.html")


def task_download(job: Job):
    work = work_dir()
    def prog(i, n, res):
        job.progress = {"hecho": i, "total": n, "ok": res.get("ok", 0)}
    res = history.download_recent(work, log=job.write, progress=prog)
    viewer.build(work, log=job.write)
    return res


def task_zip(job: Job):
    work = work_dir()
    viewer.build(work, log=job.write)
    dest = work / "visor-mis-chats.zip"
    viewer.make_zip(work, dest)
    job.write(f"ZIP creado: {dest}")
    return {"zip": str(dest)}


def task_phone(job: Job, upload: str, key: str):
    work = work_dir()
    res = android.build(Path(upload), key, work, work / "para-el-celular", log=job.write)
    rel = Path(res["carpeta"]).relative_to(work).as_posix()
    res["enlaces"] = {n: f"/archivos-trabajo/{rel}/{n}" for n in ("msgstore.db.crypt15", "Media.zip", "INSTRUCCIONES.html")
                      if (Path(res["carpeta"]) / n).exists()}
    return res


def pick_folder(title: str) -> str | None:
    """Native folder dialog (runs on this computer)."""
    result = {}
    def run():
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk(); root.withdraw(); root.attributes("-topmost", True)
        result["p"] = filedialog.askdirectory(title=title, mustexist=True) or None
        root.destroy()
    t = threading.Thread(target=run); t.start(); t.join()
    return result.get("p")


def status() -> dict:
    work = work_dir()
    info = {"version": __version__, "carpeta": str(work), "windows": sys.platform == "win32",
            "paquetes": [capture.describe(p) for p in capture.find_packages()], "historial": None,
            "visor": (work / "visor" / "ABRIR.html").is_file(), "trabajo": JOB.public() if JOB else None,
            "copias_guardadas": [p.name for p in saved_captures(work)]}
    db = work / "historial.sqlite"
    if db.is_file():
        import sqlite3
        con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            info["historial"] = {
                "mensajes": con.execute("SELECT COUNT(*) FROM message").fetchone()[0],
                "conversaciones": con.execute("SELECT COUNT(DISTINCT chat_jid) FROM message").fetchone()[0],
                "archivos": con.execute("SELECT COUNT(*) FROM file").fetchone()[0],
                "copias": [r[0] for r in con.execute("SELECT name FROM capture ORDER BY name")],
                "ultimo": con.execute("SELECT datetime(MAX(ts),'unixepoch','localtime') FROM message").fetchone()[0]}
        finally:
            con.close()
    return info


class Handler(BaseHTTPRequestHandler):
    server_version = "rescate"

    def log_message(self, fmt, *args):  # keep the console quiet
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def _file(self, path: Path, download=False):
        if not path.is_file():
            self.send_error(404); return
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix == ".opus":
            ctype = "audio/ogg"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(path.stat().st_size))
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.end_headers()
        with open(path, "rb") as f:
            while chunk := f.read(1 << 20):
                self.wfile.write(chunk)

    def _safe(self, base: Path, rel: str) -> Path | None:
        p = (base / unquote(rel)).resolve()
        return p if p.is_relative_to(base.resolve()) else None

    def do_GET(self):
        if not self._host_ok():
            self.send_error(403); return
        u = urlsplit(self.path)
        if u.path in ("/", "/index.html"):
            html = (STATIC / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", TOKEN)
            body = html.encode()
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        if u.path.startswith("/static/"):
            p = self._safe(STATIC, u.path[len("/static/"):])
            return self._file(p) if p else self.send_error(404)
        if u.path.startswith("/visor/"):
            rel = u.path[len("/visor/"):]
            # only the viewer pages and the recovered files, never the databases or uploads
            p = self._safe(work_dir(), rel) if rel.startswith(("visor/", "archivos/")) else None
            return self._file(p) if p else self.send_error(404)
        if u.path.startswith("/archivos-trabajo/"):
            if parse_qs(u.query).get("t", [""])[0] != TOKEN:
                self.send_error(403); return
            p = self._safe(work_dir(), u.path[len("/archivos-trabajo/"):])
            return self._file(p, download=not p.name.endswith(".html")) if p else self.send_error(404)
        if u.path == "/api/estado":
            if self.headers.get("X-Token") != TOKEN:
                self.send_error(403); return
            return self._json(status())
        self.send_error(404)

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-Token") != TOKEN:
            self.send_error(403); return
        u = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        try:
            if u.path == "/api/subir":
                name = Path(unquote(parse_qs(u.query).get("nombre", ["copia.crypt15"])[0])).name
                dest = work_dir() / "subidas"; dest.mkdir(parents=True, exist_ok=True)
                target = dest / name
                with open(target, "wb") as f:
                    left = length
                    while left > 0:
                        chunk = self.rfile.read(min(left, 1 << 20))
                        if not chunk:
                            break
                        f.write(chunk); left -= len(chunk)
                return self._json({"archivo": str(target), "bytes": target.stat().st_size})
            data = json.loads(self.rfile.read(length) or b"{}")
            if u.path == "/api/carpeta":
                p = pick_folder("Elige la carpeta de trabajo (ahí se guardan tus copias)")
                if p:
                    cfg = load_config(); cfg["carpeta"] = p; save_config(cfg)
                return self._json(status())
            if u.path == "/api/elegir-paquete":
                return self._json({"carpeta": pick_folder("Elige la carpeta copiada del paquete de WhatsApp Desktop")})
            if u.path == "/api/copiar":
                start_job("Copiar y leer los chats", task_capture, data.get("paquete"), data.get("carpeta"))
            elif u.path == "/api/releer":
                start_job("Volver a leer las copias guardadas", task_reprocess)
            elif u.path == "/api/descargar":
                start_job("Descargar adjuntos recientes", task_download)
            elif u.path == "/api/zip":
                start_job("Crear ZIP del visor", task_zip)
            elif u.path == "/api/celular":
                key = data.get("clave") or ""
                start_job("Preparar la copia para el celular", task_phone, data.get("archivo") or "", key)
                data["clave"] = None
            elif u.path == "/api/abrir":
                p = Path(data.get("ruta") or work_dir())
                if p.exists() and sys.platform == "win32":
                    os.startfile(p)  # noqa: S606
                return self._json({"ok": True})
            else:
                self.send_error(404); return
            return self._json({"ok": True})
        except Exception as e:
            return self._json({"error": str(e)}, 400)


def free_port(preferred: int = 8765) -> int:
    for port in [preferred] + list(range(preferred + 1, preferred + 50)):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port)); return port
            except OSError:
                continue
    raise RuntimeError("No hay puertos libres")


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Rescate de WhatsApp Desktop → Android")
    ap.add_argument("--puerto", type=int, default=8765)
    ap.add_argument("--no-abrir", action="store_true", help="No abrir el navegador automáticamente")
    a = ap.parse_args(argv)
    port = free_port(a.puerto)
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"Rescate de WhatsApp {__version__} — abre {url} en tu navegador (Ctrl+C para salir).")
    if not a.no_abrir:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
