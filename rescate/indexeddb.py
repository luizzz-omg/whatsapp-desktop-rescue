"""Reading WhatsApp Desktop's IndexedDB ("model-storage") with the bundled ccl_chromium_reader.

Two details matter for complete results:
- For every LevelDB key only the newest version counts, and only if it is live; this is applied both to the
  records and to the external blob references, before deserializing.
- Array-buffer views must be registered as objects in the V8 deserializer, or later back-references in the
  same record point to the wrong object and the record fails to decode.
"""
from __future__ import annotations

import sys
from collections import Counter
from contextlib import contextmanager
from copy import copy
from pathlib import Path

_VENDOR = str(Path(__file__).resolve().parent / "_vendor")
if _VENDOR not in sys.path:
    sys.path.insert(0, _VENDOR)

from ccl_chromium_reader import ccl_chromium_indexeddb as idx  # noqa: E402


class _V8(idx.ccl_v8_value_deserializer.Deserializer):
    def _wrap_js_array_buffer_view(self, raw):  # noqa: D401
        view = super()._wrap_js_array_buffer_view(raw)
        self._objects.append(view)
        return view


idx.ccl_v8_value_deserializer.Deserializer = _V8


def leveldb_dirs(indexeddb: Path) -> tuple[Path, Path]:
    leveldb = next((p for p in indexeddb.glob("*web.whatsapp.com*.leveldb")), None) or next(indexeddb.glob("*.leveldb"), None)
    if leveldb is None:
        raise FileNotFoundError("No hay base IndexedDB de WhatsApp en la copia.")
    blob = leveldb.with_name(leveldb.name.replace(".leveldb", ".blob"))
    return leveldb, blob


@contextmanager
def model_storage(indexeddb: Path):
    leveldb, blob = leveldb_dirs(indexeddb)
    with idx.WrappedIndexDB(leveldb, blob if blob.exists() else None) as w:
        yield w["model-storage"]


def live_records(store, stats: Counter | None = None):
    """Yield the current value (dict) of every record of an object store."""
    stats = stats if stats is not None else Counter()
    raw = store._raw_db
    dbid, sid = store._dbid_no, store.object_store_id
    data_prefix = idx.IndexedDb.make_prefix(dbid, sid, 1)
    blob_prefix = idx.IndexedDb.make_prefix(dbid, sid, 3)
    latest = {}
    for r in raw._fetched_records:
        key = r.user_key
        if key.startswith((data_prefix, blob_prefix)):
            if key not in latest or r.seq > latest[key].seq:
                latest[key] = r
    live = {k: r for k, r in latest.items() if r.state == idx.ccl_leveldb.KeyState.Live and r.value}
    view = copy(raw)
    view._fetched_records = list(live.values())
    view._blob_lookup_cache = {}
    pending = {k[len(data_prefix):] for k in live if k.startswith(data_prefix)}

    def bad(key, data):
        stats["no_decodificados"] += 1

    for item in view.iterate_records(dbid, sid, bad_deserializer_data_handler=bad):
        pending.discard(item.key.raw_key)
        if isinstance(item.value, dict):
            yield item.value
    stats["pendientes"] += len(pending)


def store_names(db) -> list[str]:
    return [str(s) for s in db.object_store_names]
