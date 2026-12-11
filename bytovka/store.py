"""SQLite – co už jsme viděli, ID stránek v Notionu, historie cen."""
from __future__ import annotations

import json
import re
import sqlite3
import time

from .geo import haversine_m, normalize
from .models import Listing

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    key TEXT PRIMARY KEY,
    source TEXT, kind TEXT,
    rent INTEGER, total INTEGER, area REAL, lat REAL, lon REAL,
    first_seen REAL, last_seen REAL,
    notion_page_id TEXT,
    status TEXT,              -- 'saved' | 'rejected' | 'duplicate'
    reject_reason TEXT,
    data TEXT
);
"""


class Store:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def get(self, key: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM listings WHERE key=?", (key,)).fetchone()

    def touch(self, key: str, rent: int | None) -> None:
        self.db.execute("UPDATE listings SET last_seen=? WHERE key=?", (time.time(), key))
        self.db.commit()

    def save(self, l: Listing, status: str, reason: str = "", notion_page_id: str | None = None) -> None:
        now = time.time()
        self.db.execute(
            """INSERT INTO listings (key, source, kind, rent, total, area, lat, lon, first_seen, last_seen,
                                     notion_page_id, status, reject_reason, data)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(key) DO UPDATE SET rent=excluded.rent, total=excluded.total,
                   last_seen=excluded.last_seen,
                   notion_page_id=COALESCE(excluded.notion_page_id, listings.notion_page_id),
                   status=excluded.status, reject_reason=excluded.reject_reason, data=excluded.data""",
            (l.key, l.source, l.kind, l.rent, l.total_estimated, l.area_m2, l.lat, l.lon, now, now,
             notion_page_id, status, reason, json.dumps(l.to_dict(), ensure_ascii=False, default=str)),
        )
        self.db.commit()

    def update_price(self, key: str, rent: int, total: int) -> None:
        self.db.execute("UPDATE listings SET rent=?, total=?, last_seen=? WHERE key=?",
                        (rent, total, time.time(), key))
        self.db.commit()

    def find_duplicate(self, l: Listing) -> str | None:
        """Stejný byt už uložený v Notionu – na jiném portálu, nebo znovu vložený pod novým ID
        či s jiným typem (1+1 vs 2+kk). Viz same_flat."""
        rows = self.db.execute(
            "SELECT key, data FROM listings WHERE status='saved' AND key != ?", (l.key,)
        ).fetchall()
        for r in rows:
            if not r["data"]:
                continue
            if same_flat(l, json.loads(r["data"])):
                return r["key"]
        return None


_STREET_JUNK = re.compile(r"\b(praha|prague|pronajem|byt|bytu|ul|ulice|okres|hlavni mesto)\b|\d+|[^a-z ]")


def _street(address: str) -> str:
    """První část adresy bez čísel – „Slezská, Praha 3 - Vinohrady“ → „slezska“."""
    first = normalize(address or "").split(",")[0]
    street = " ".join(_STREET_JUNK.sub(" ", first).split())
    return street if len(street) >= 4 else ""


def _get(o, name):
    return o.get(name) if isinstance(o, dict) else getattr(o, name, None)


def same_flat(a, b) -> bool:
    """a, b = Listing nebo dict z Listing.to_dict().
    Místo: GPS do 120 m, nebo stejná ulice (adresa / název / začátek popisu).
    Plocha ±3 m² (když ji znají oba). Cena: nájem ±1000 Kč nebo celkem ±1500 Kč."""
    a_lat, a_lon, b_lat, b_lon = (_get(a, "lat"), _get(a, "lon"), _get(b, "lat"), _get(b, "lon"))
    if None not in (a_lat, a_lon, b_lat, b_lon):
        if haversine_m(a_lat, a_lon, b_lat, b_lon) > 120:
            return False
    else:
        sa, sb = _street(_get(a, "address") or ""), _street(_get(b, "address") or "")
        text_a = normalize(f"{_get(a, 'title') or ''} {_get(a, 'address') or ''} {(_get(a, 'description') or '')[:400]}")
        text_b = normalize(f"{_get(b, 'title') or ''} {_get(b, 'address') or ''} {(_get(b, 'description') or '')[:400]}")
        if not ((sb and sb in text_a) or (sa and sa in text_b)):
            return False
    aa, ab = _get(a, "area_m2"), _get(b, "area_m2")
    if aa and ab:
        if abs(float(aa) - float(ab)) > 3:
            return False
    ra, rb = _get(a, "rent"), _get(b, "rent")
    ta, tb = _get(a, "total_estimated"), _get(b, "total_estimated")
    rent_ok = bool(ra and rb and abs(ra - rb) <= 1000)
    total_ok = bool(ta and tb and abs(ta - tb) <= 1500)
    return rent_ok or total_ok
