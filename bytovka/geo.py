"""Zóny a stanice metra. Souřadnice jsou přibližné (±100 m), na filtrování to stačí."""
from __future__ import annotations

import math
import unicodedata

# (název, lat, lon)
METRO_STATIONS: list[tuple[str, float, float]] = [
    # A – Praha 6
    ("Nemocnice Motol", 50.0749, 14.3407),
    ("Petřiny", 50.0867, 14.3450),
    ("Nádraží Veleslavín", 50.0958, 14.3473),
    ("Bořislavka", 50.0985, 14.3627),
    ("Dejvická", 50.1004, 14.3930),
    ("Hradčanská", 50.0973, 14.4040),
    ("Malostranská", 50.0909, 14.4097),
    # A – centrum / Vinohrady
    ("Staroměstská", 50.0884, 14.4170),
    ("Můstek", 50.0835, 14.4243),
    ("Muzeum", 50.0794, 14.4307),
    ("Náměstí Míru", 50.0754, 14.4378),
    ("Jiřího z Poděbrad", 50.0778, 14.4502),
    ("Flora", 50.0782, 14.4625),
    ("Želivského", 50.0782, 14.4743),
    # C
    ("Nádraží Holešovice", 50.1093, 14.4404),
    ("Vltavská", 50.0997, 14.4382),
    ("Florenc", 50.0905, 14.4393),
    ("Hlavní nádraží", 50.0832, 14.4344),
    ("I. P. Pavlova", 50.0751, 14.4304),
    # B
    ("Náměstí Republiky", 50.0890, 14.4310),
    ("Křižíkova", 50.0928, 14.4519),
    ("Invalidovna", 50.0969, 14.4637),
]


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def nearest_metro(lat: float, lon: float) -> tuple[str, int]:
    best = min(METRO_STATIONS, key=lambda s: haversine_m(lat, lon, s[1], s[2]))
    return best[0], int(haversine_m(lat, lon, best[1], best[2]))


def normalize(text: str) -> str:
    """Bez diakritiky, malými písmeny – pro porovnávání názvů čtvrtí."""
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def match_zone(zones: list[dict], lat: float | None, lon: float | None, address: str,
               psc: str | None = None) -> dict | None:
    """Vrátí první zónu (nejvyšší prioritu), do které inzerát spadá.

    Nejdřív GPS (kruh kolem středu). Když kruh nesedí nebo GPS chybí: název čtvrti v adrese,
    pak PSČ (Bazoš GPS nemá, PSČ ano). Nechtěné čtvrti vyřazuje až search.exclude_parts.
    """
    ordered = sorted(zones, key=lambda z: z.get("priority", 99))
    if lat is not None and lon is not None:
        for z in ordered:
            if haversine_m(lat, lon, z["lat"], z["lon"]) <= z["radius_m"]:
                return z
    # mimo kruhy (nebo bez GPS): rozhoduje čtvrť v adrese – kruh je jen přibližný tvar čtvrti
    addr = normalize(address)
    for z in ordered:
        if any(normalize(k) in addr for k in z.get("keywords", [])):
            return z
    if psc:
        p = psc.replace(" ", "")
        for z in ordered:
            if any(p.startswith(str(x).replace(" ", "")) for x in z.get("psc", [])):
                return z
    return None
