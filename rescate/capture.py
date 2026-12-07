"""Finding WhatsApp Desktop's data and making a verified, read-only copy of it.

WhatsApp keeps writing while it runs, so the databases are copied with shared reads, and the copy is repeated
until a pass sees no change before and after copying and every copied file matches its source hash.
Nothing in the WhatsApp folder is modified.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from datetime import datetime
from pathlib import Path

from . import winapi

PACKAGE_GLOB = "5319275A.*_cv1g1gvanyjgm"
SKIP_NAMES = {"LOCK", "LOG", "LOG.old"}


def find_packages() -> list[Path]:
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages"
    if not base.is_dir():
        return []
    return sorted(p for p in base.glob(PACKAGE_GLOB) if (p / "LocalState").is_dir() or (p / "LocalCache").is_dir())


def describe(package: Path) -> dict:
    ls = package / "LocalState"
    profile = package / "LocalCache" / "EBWebView" / "Default"
    sessions = [p for p in (ls / "sessions").glob("*") if (p / "genericStorage.db").is_file()] if (ls / "sessions").is_dir() else []
    idb = profile / "IndexedDB"
    size = sum(f.stat().st_size for f in idb.rglob("*") if f.is_file()) if idb.is_dir() else 0
    last = max((f.stat().st_mtime for s in sessions for f in s.glob("genericStorage.db*")), default=None)
    return {
        "ruta": str(package),
        "nombre": package.name.split("_")[0],
        "sesion_guardada": (ls / "session.db").is_file() and bool(sessions),
        "cuentas": len(sessions),
        "indexeddb_mb": round(size / 1e6, 1),
        "ultima_actividad": datetime.fromtimestamp(last).strftime("%Y-%m-%d %H:%M") if last else None,
    }


def _sources(package: Path) -> dict[str, Path]:
    """Map of relative name in the copy -> source file."""
    ls = package / "LocalState"
    profile = package / "LocalCache" / "EBWebView" / "Default"
    files: dict[str, Path] = {}
    groups = {"IndexedDB": profile / "IndexedDB", "Cache": profile / "Cache", "WebStorage": profile / "WebStorage",
              "CacheStorage": profile / "Service Worker" / "CacheStorage", "LocalStorage": profile / "Local Storage"}
    for name, folder in groups.items():
        if folder.is_dir():
            for p in folder.rglob("*"):
                if p.is_file() and p.name not in SKIP_NAMES:
                    files[f"{name}/{p.relative_to(folder).as_posix()}"] = p
    for f in ("session.db", "session.db-wal"):
        if (ls / f).is_file():
            files[f"LocalState/{f}"] = ls / f
    if (ls / "sessions").is_dir():
        for acct in (ls / "sessions").iterdir():
            if acct.is_dir():
                for p in acct.rglob("*"):
                    if p.is_file() and not p.name.endswith("-shm"):
                        files[f"LocalState/sessions/{acct.name}/{p.relative_to(acct).as_posix()}"] = p
    return files


def _critical(name: str) -> bool:
    return name.startswith(("IndexedDB/", "LocalState/session.db")) or (
        name.startswith("LocalState/sessions/") and ".db" in name)


def _stat(files: dict[str, Path]) -> dict[str, tuple[int, int]]:
    out = {}
    for n, p in files.items():
        try:
            s = p.stat(); out[n] = (s.st_size, s.st_mtime_ns)
        except FileNotFoundError:
            out[n] = (-1, -1)
    return out


def _copy(src: Path, dst: Path) -> str:
    dst.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    with winapi.open_shared(src) as s, open(dst, "wb") as d:
        while block := s.read(1 << 20):
            d.write(block); h.update(block)
    return h.hexdigest()


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with winapi.open_shared(path) as s:
        while block := s.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def _tolerant_copy(files: dict[str, Path], staging: Path) -> dict[str, str]:
    """Copy whatever can be read right now; used only when WhatsApp never stopped writing."""
    sums = {}
    for n, p in files.items():
        try:
            sums[n] = _copy(p, staging / n)
        except (FileNotFoundError, PermissionError):
            pass
    return sums


def capture(package: Path, dest_root: Path, log=print, attempts: int = 12) -> Path:
    """Copy WhatsApp Desktop's data into dest_root/<timestamp>/ and return that folder.

    The copy is never discarded: if WhatsApp keeps writing on every attempt, the last attempt is kept and marked
    as not fully stable (it is still readable), because once the session closes there is no second chance.
    """
    sources = _sources(package)
    if not any(n.startswith("IndexedDB/") and ".leveldb/" in n for n in sources):
        raise RuntimeError("Esta instalación de WhatsApp Desktop no tiene datos de chats. ¿La sesión ya se cerró? "
                           "Si tienes una copia de la carpeta del paquete, usa «Usar una copia de la carpeta del paquete».")
    need = sum(p.stat().st_size for p in sources.values() if p.exists()) * 1.1 + 500e6
    dest_root.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(dest_root).free
    if free < need:
        raise RuntimeError(f"No hay espacio suficiente en el disco de la carpeta de trabajo: se necesitan unos "
                           f"{need / 1e9:.1f} GB y hay {free / 1e9:.1f} GB libres. Libera espacio o elige otra carpeta.")
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    dest = dest_root / stamp
    staging = dest_root / f".{stamp}.tmp"
    if staging.exists():
        shutil.rmtree(staging)
    sums: dict[str, str] = {}
    stable = False
    for attempt in range(1, attempts + 1):
        files = {n: p for n, p in _sources(package).items() if _critical(n)}
        before = _stat(files)
        try:
            sums = {n: _copy(p, staging / n) for n, p in files.items()}
            after = {n: p for n, p in _sources(package).items() if _critical(n)}
            # same files (no database file appeared or vanished), unchanged, and identical to the copy
            stable = set(after) == set(files) and before == _stat(files) and all(_sha(p) == sums[n] for n, p in files.items())
        except (FileNotFoundError, PermissionError):
            stable = False
        if stable:
            log(f"Bases copiadas sin cambios durante la lectura (intento {attempt}).")
            break
        if attempt < attempts:
            log(f"WhatsApp escribió durante la copia; se repite (intento {attempt} de {attempts}).")
            shutil.rmtree(staging, ignore_errors=True)
            time.sleep(1.5)
    if not stable:
        # keep the last attempt instead of losing everything
        shutil.rmtree(staging, ignore_errors=True)
        sums = _tolerant_copy({n: p for n, p in _sources(package).items() if _critical(n)}, staging)
        log("AVISO: WhatsApp no dejó de escribir durante la copia. Se guardó igualmente (se puede leer). "
            "Para una copia perfecta, sal de WhatsApp Desktop desde el icono de la bandeja (sin cerrar sesión) y repite.")
    unstable = []
    others = {n: p for n, p in _sources(package).items() if not _critical(n)}
    log(f"Copiando cachés y archivos ({len(others)})…")
    for n, p in others.items():
        try:
            h = _copy(p, staging / n)
            if _sha(p) == h:
                sums[n] = h
            else:
                unstable.append(n); (staging / n).unlink(missing_ok=True)
        except (FileNotFoundError, PermissionError):
            unstable.append(n)
    manifest = {"fecha": datetime.now().isoformat(timespec="seconds"), "paquete": package.name, "estable": stable,
                "archivos": len(sums), "inestables": len(unstable), "sha256": sums}
    (staging / "manifiesto.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    staging.rename(dest)
    log(f"Copia guardada en {dest}: {len(sums)} archivos ({len(unstable)} de caché cambiaron y se omitieron).")
    save_native(dest, log)
    return dest


def save_native(dest: Path, log=print) -> bool:
    """Store already-opened copies of the native databases inside the capture.

    Their keys depend on this Windows user and PC. Saving them open now keeps the capture readable later even if
    WhatsApp's session is closed, Windows is reinstalled or the folder is moved to another computer.
    """
    from . import desktop_keys, sqlcrypt
    ls = dest / "LocalState"
    if not (ls / "session.db").is_file():
        return False
    try:
        keys = desktop_keys.native_keys(ls)
    except Exception as e:
        log(f"No se pudo abrir la base nativa de mensajes ({e}). La copia se leerá solo con IndexedDB.")
        return False
    acct = ls / "sessions" / keys.account_folder
    out = dest / "nativo"
    out.mkdir(exist_ok=True)
    ok = False
    for key, name, target in ((keys.messages_key, "genericStorage.db", "mensajes.db"), (keys.media_key, "mediaDownloads.db", "descargas.db")):
        if key and (acct / name).is_file():
            try:
                sqlcrypt.decrypt_database(key, acct / name, acct / (name + "-wal"), out / target)
                ok = ok or target == "mensajes.db"
            except Exception as e:
                log(f"No se pudo abrir {name}: {e}")
    if ok:
        log("Base nativa de mensajes abierta y guardada dentro de la copia.")
    return ok


def capture_from_folder(folder: Path, dest_root: Path, log=print) -> Path:
    """Use a folder that is (or contains) a copied WhatsApp Desktop package, e.g. a backup of AppData."""
    candidates = [folder] + list(folder.glob(PACKAGE_GLOB)) + list(folder.glob(f"*/{PACKAGE_GLOB}"))
    pkg = next((c for c in candidates if (c / "LocalCache").is_dir() or (c / "LocalState").is_dir()), None)
    if pkg is None:
        raise FileNotFoundError("La carpeta no contiene una copia del paquete de WhatsApp Desktop.")
    return capture(pkg, dest_root, log=log)
