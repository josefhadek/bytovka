"""UlovDomov.cz (přejmenovává se na Livendo) – výpis si web tahá z API ud.api.ulovdomov.cz.

Endpoint a tělo dotazu jsou ověřené z prohlížeče, tvar odpovědi ne – inzeráty proto hledá
obecný parser (objekt s id + cenou + GPS/adresou) a pole mapuje podle běžných názvů.
První stránka odpovědi se ukládá do debug/ulovdomov_api_rent.json.
"""
from __future__ import annotations

import json
import logging
import re

import requests

from ..models import Listing
from ._common import HEADERS, embedded_json, kind_in, normalize, num, save_debug, walk_json

log = logging.getLogger(__name__)

PRICE_KEYS = ("rentalPrice", "monthlyPrice", "price", "priceRent", "rent", "priceValue")
CHARGES_KEYS = ("monthlyFeesPrice", "monthlyFee", "monthlyFees", "fees", "charges", "utilities",
                "utilitiesPrice", "priceFees")
LAT_KEYS = ("lat", "latitude")
LNG_KEYS = ("lng", "lon", "longitude")


def _first(d: dict, keys) -> object:
    for k in keys:
        if k in d and d[k] not in (None, ""):
            v = d[k]
            if isinstance(v, dict):  # {"value": 18000, "currency": "CZK"}
                v = v.get("value") or v.get("amount") or v.get("price")
            return v
    return None


def _geo(d: dict) -> tuple[float | None, float | None]:
    for holder in (d, d.get("gps") or {}, d.get("geo") or {}, d.get("location") or {},
                   d.get("geoCoordinates") or {}, d.get("locality") or {}):
        if isinstance(holder, dict):
            lat, lng = _first(holder, LAT_KEYS), _first(holder, LNG_KEYS)
            try:
                if lat and lng:
                    return float(lat), float(lng)
            except (TypeError, ValueError):
                pass
    return None, None


def _looks_like_offer(d: dict) -> bool:
    has_id = any(k in d for k in ("id", "offerId", "estateId"))
    price = num(_first(d, PRICE_KEYS))
    return has_id and price is not None and 3000 <= price <= 80000


def parse_html(html: str, base_url: str) -> list[Listing]:
    out: list[Listing] = []
    for blob in embedded_json(html):
        out += parse_json_blob(blob, base_url)
    return list({l.key: l for l in out}.values())


def _txt(v) -> str | None:
    if isinstance(v, (str, int)):
        return str(v)
    if isinstance(v, dict):
        t = v.get("title") or v.get("name") or v.get("label")
        return str(t) if t else None
    return None


def _disp(raw: str) -> str:
    """„onePlusKk“ / „ONE_PLUS_KK“ / „1+kk“ → „1+kk“."""
    t = re.sub(r"[_\s-]", "", str(raw).lower())
    for word, digit in (("one", "1"), ("two", "2"), ("three", "3"), ("four", "4"), ("plus", "+")):
        t = t.replace(word, digit)
    return t


def parse_json_blob(blob, base_url: str) -> list[Listing]:
    out: dict[str, Listing] = {}
    for d in walk_json(blob):
        if not _looks_like_offer(d):
            continue
        lat, lng = _geo(d)
        addr_parts = [t for k in ("street", "villagePart", "village", "cityPart", "city", "address")
                      if (t := _txt(d.get(k)))]
        if isinstance(d.get("address"), dict) and not _txt(d.get("address")):
            addr_parts += [str(v) for v in d["address"].values() if isinstance(v, str)]
        # bez duplicit a bez SEO slugů („Žižkov“ vs „zizkov“)
        seen_norm: set[str] = set()
        clean = []
        for p in addr_parts:
            n = normalize(p).replace("-", " ")
            if n in seen_norm or (p.islower() and n in {normalize(c) for c in clean}):
                continue
            seen_norm.add(n)
            clean.append(p)
        addr_parts = clean
        if lat is None and not addr_parts:
            continue
        sid = str(_first(d, ("id", "offerId", "estateId")))
        disp = _txt(_first(d, ("disposition", "dispositionLabel", "layout"))) or ""
        title = _txt(_first(d, ("title", "name"))) or ""
        seo = _first(d, ("seo", "slug", "url", "absoluteUrl", "link"))
        root = re.match(r"https?://[^/]+", base_url).group(0)
        url = seo if isinstance(seo, str) and seo.startswith("http") else \
            (root + "/" + seo.lstrip("/") if isinstance(seo, str) else f"{root}/inzerat/x/{sid}")
        out[sid] = Listing(
            source="ulovdomov", source_id=sid, url=url,
            title=title or f"Pronájem bytu {_disp(disp)}",
            kind=(k if (k := kind_in(_disp(disp))) != "jiné" else kind_in(title)),
            rent=num(_first(d, PRICE_KEYS)),
            charges=num(_first(d, CHARGES_KEYS)),
            area_m2=float(num(_first(d, ("area", "acreage", "floorArea", "usableArea"))) or 0) or None,
            address=", ".join(dict.fromkeys(addr_parts)),
            lat=lat, lon=lng,
            description=str(_first(d, ("description", "perex", "text")) or ""),
            agency=None,
        )
    return list(out.values())


API = "https://ud.api.ulovdomov.cz/v2/offer/find"
API_HEADERS = {
    **HEADERS,
    "Accept": "*/*",
    "Content-Type": "application/json",
    "Authorization": "Bearer",
    "Origin": "https://www.ulovdomov.cz",
    "Referer": "https://www.ulovdomov.cz/",
}


def _bounds(cfg: dict) -> dict:
    """Obdélník kolem všech zón (+ malá rezerva) – API vrací jen to, co je v mapě."""
    pad = 0.004
    lats = [z["lat"] for z in cfg["zones"]]
    lons = [z["lon"] for z in cfg["zones"]]
    rad = max(z["radius_m"] for z in cfg["zones"]) / 111_000
    return {
        "northEast": {"lat": round(max(lats) + rad + pad, 4), "lng": round(max(lons) + rad * 1.6 + pad, 4)},
        "southWest": {"lat": round(min(lats) - rad - pad, 4), "lng": round(min(lons) - rad * 1.6 - pad, 4)},
    }


def search(cfg: dict, session: requests.Session | None = None) -> list[Listing]:
    """Ověřeno podle požadavku z prohlížeče (30. 11. 2026):
    POST ud.api.ulovdomov.cz/v2/offer/find?page=1&perPage=20&sorting=latest
    tělo {"bounds": {...}, "parameters": [{"name": "offerType", "value": "rent"}, ...]}
    Tvar odpovědi neznám → inzeráty hledá obecný parser (id + cena + GPS/adresa).
    """
    session = session or requests.Session()
    src = cfg["sources"].get("ulovdomov", {})
    offer_types = ["rent"] + (["coliving"] if "pokoj" in cfg["search"]["kinds"] else [])
    out: dict[str, Listing] = {}
    for offer_type in offer_types:
        body = {"bounds": _bounds(cfg),
                "parameters": [{"name": "offerType", "value": offer_type},
                               {"name": "propertyType", "value": "flat"}]}
        for page in range(1, src.get("max_pages", 5) + 1):
            r = session.post(API, params={"page": page, "perPage": 20, "sorting": "latest"},
                             json=body, headers=API_HEADERS, timeout=25)
            if r.status_code >= 400 and offer_type != "rent":
                log.info("ulovdomov: typ %s API nebere (%s) – přeskakuji", offer_type, r.status_code)
                break
            r.raise_for_status()
            data = r.json()
            if page == 1:
                save_debug(f"ulovdomov_api_{offer_type}.json", json.dumps(data, ensure_ascii=False, indent=1)[:200_000])
            items = parse_json_blob(data, "https://www.ulovdomov.cz")
            if offer_type == "coliving":
                for l in items:
                    l.kind = "pokoj"
            new = [l for l in items if l.key not in out]
            for l in new:
                out[l.key] = l
            if len(items) < 20 or not new:
                break
    if not out:
        log.warning("ulovdomov: API odpovědělo, ale nenašel jsem v odpovědi inzeráty – "
                    "pošli debug/ulovdomov_api_rent.json")
    return list(out.values())
