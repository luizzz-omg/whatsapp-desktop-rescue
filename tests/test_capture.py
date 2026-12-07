import json
import os
from pathlib import Path

import pytest

from rescate import capture


def _fake_package(root: Path) -> Path:
    pkg = root / "5319275A.WhatsAppDesktop_cv1g1gvanyjgm"
    idb = pkg / "LocalCache/EBWebView/Default/IndexedDB/https_web.whatsapp.com_0.indexeddb.leveldb"
    idb.mkdir(parents=True)
    (idb / "000001.log").write_bytes(os.urandom(5000))
    (idb / "MANIFEST-000001").write_bytes(os.urandom(100))
    cache = pkg / "LocalCache/EBWebView/Default/Cache/Cache_Data"
    cache.mkdir(parents=True)
    (cache / "data_0").write_bytes(os.urandom(2000))
    return pkg


def test_stable_copy(tmp_path):
    pkg = _fake_package(tmp_path)
    dest = capture.capture(pkg, tmp_path / "copias", log=lambda *_: None)
    man = json.loads((dest / "manifiesto.json").read_text(encoding="utf-8"))
    assert man["estable"] is True and man["archivos"] == 3
    assert (dest / "IndexedDB/https_web.whatsapp.com_0.indexeddb.leveldb/000001.log").read_bytes() == \
        (pkg / "LocalCache/EBWebView/Default/IndexedDB/https_web.whatsapp.com_0.indexeddb.leveldb/000001.log").read_bytes()


def test_copy_is_kept_even_if_whatsapp_never_stops_writing(tmp_path, monkeypatch):
    pkg = _fake_package(tmp_path)
    monkeypatch.setattr(capture, "_sha", lambda p: "cambia-siempre")
    monkeypatch.setattr(capture.time, "sleep", lambda s: None)
    dest = capture.capture(pkg, tmp_path / "copias", log=lambda *_: None, attempts=3)
    man = json.loads((dest / "manifiesto.json").read_text(encoding="utf-8"))
    assert man["estable"] is False
    assert (dest / "IndexedDB/https_web.whatsapp.com_0.indexeddb.leveldb/MANIFEST-000001").is_file()


def test_refuses_when_there_is_no_chat_data(tmp_path):
    pkg = tmp_path / "5319275A.WhatsAppDesktop_cv1g1gvanyjgm"
    (pkg / "LocalState").mkdir(parents=True)
    with pytest.raises(RuntimeError):
        capture.capture(pkg, tmp_path / "copias", log=lambda *_: None)
