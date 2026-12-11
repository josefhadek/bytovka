"""Sreality – nový web (Next.js). Staré /api/cs/v2/estates vrací 404 (ověřeno 30. 11. 2026).

Výpis je přímo v HTML stránky hledání, v <script id="__NEXT_DATA__"> →
props.pageProps.dehydratedState.queries[queryKey[0] == "estatesSearch"].state.data.results
(ověřeno na skutečné stránce https://www.sreality.cz/hledani/pronajem/byty/praha).

Každý výsledek má: id, name („Pronájem bytu 1+kk 37 m²“), categorySubCb {name, value},
priceCzk, locality {latitude, longitude, district, cityPart, street, *SeoName}, premiseId (= realitka).
Řazení je výchozí od nejnovějších (sort "-date"), 22 inzerátů na stránku, další stránky ?strana=N.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import requests

from ..models import Listing
from ._common import HEADERS, embedded_json, normalize, num, save_debug, walk_json

log = logging.getLogger(__name__)

SEARCH = "https://www.sreality.cz/hledani/pronajem/byty/praha"
DETAIL = "https://www.sreality.cz/detail/pronajem/byt/{kind}/{seo}/{id}"

# slug pro parametr ?velikost= (ověřeno pro 1+kk a 1+1 z odkazů na stránce; „pokoj“ je odhad)
VELIKOST = {"1+kk": "1+kk", "1+1": "1+1", "2+kk": "2+kk", "2+1": "2+1", "pokoj": "pokoj"}
SUB_TO_KIND = {2: "1+kk", 3: "1+1", 4: "2+kk", 5: "2+1", 47: "pokoj"}


def _next_data(html: str) -> dict | None:
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


def results_from_html(html: str) -> tuple[list[dict], dict]:
    """Vrátí (results, pagination) ze stránky hledání."""
    data = _next_data(html) or {}
    queries = (((data.get("props") or {}).get("pageProps") or {}).get("dehydratedState") or {}).get("queries") or []
    for q in queries:
        key = q.get("queryKey") or []
        if key and key[0] == "estatesSearch":
            d = (q.get("state") or {}).get("data") or {}
            return d.get("results") or [], d.get("pagination") or {}
    return [], {}


def _seo(loc: dict) -> str:
    parts = [loc.get("citySeoName"), loc.get("cityPartSeoName"), loc.get("streetSeoName")]
    return "-".join(p for p in parts if p) or "praha"


def parse_result(e: dict) -> Listing:
    sub = (e.get("categorySubCb") or {})
    kind = SUB_TO_KIND.get(sub.get("value"))
    name = e.get("name") or ""
    if kind is None:
        low = (sub.get("name") or name).lower()
        from ._common import kind_in
        kind = kind_in(low)
    loc = e.get("locality") or {}
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*m²", name)
    address = ", ".join(p for p in (loc.get("street"), f"{loc.get('district') or ''} - {loc.get('cityPart') or ''}".strip(" -"))
                        if p)
    return Listing(
        source="sreality",
        source_id=str(e["id"]),
        url=DETAIL.format(kind=kind if kind != "jiné" else (sub.get("name") or "x"), seo=_seo(loc), id=e["id"]),
        title=name,
        kind=kind,
        rent=num(round(e["priceCzk"])) if e.get("priceCzk") else None,
        area_m2=float(m.group(1).replace(",", ".")) if m else None,
        address=address,
        lat=loc.get("latitude"),
        lon=loc.get("longitude"),
        agency=True if e.get("premiseId") else False,
        extra={"district": loc.get("district"), "cityPart": loc.get("cityPart")},
    )


def search(cfg: dict, session: requests.Session | None = None) -> list[Listing]:
    session = session or requests.Session()
    src = cfg["sources"].get("sreality", {})
    out: dict[str, Listing] = {}
    for kind in cfg["search"]["kinds"]:
        if kind not in VELIKOST:
            continue
        for page in range(1, src.get("max_pages", 3) + 1):
            params = {"velikost": VELIKOST[kind]}
            if page > 1:
                params["strana"] = page
            r = session.get(SEARCH, params=params, headers=HEADERS, timeout=25)
            r.raise_for_status()
            if page == 1:
                save_debug(f"sreality_list_{kind.replace('+', '')}.html", r.text)
            results, pag = results_from_html(r.text)
            if not results:
                if page == 1:
                    log.warning("sreality (%s): ve stránce nejsou výsledky – pošli debug/sreality_list_*.html", kind)
                break
            new = 0
            for e in results:
                try:
                    l = parse_result(e)
                except Exception as exc:
                    log.warning("sreality: nelze parsovat %s: %s", e.get("id"), exc)
                    continue
                if l.key not in out:
                    out[l.key] = l
                    new += 1
            # parametr velikost web nemusel vzít – pak chodí všechny dispozice; filtr stejně děláme sami
            if not new or (pag.get("offset", 0) + pag.get("limit", 22)) >= pag.get("total", 0):
                break
            time.sleep(1.0)
    return list(out.values())


# ---------- detail ----------
_ITEM_MAP = {
    "poplatky": "charges",
    "naklady": "charges",
    "kauce": "deposit",
    "nastehovani": "available_from",
    "uzitna plocha": "area",
}


_FEE_RE = re.compile(r"(?:poplat|zaloh|energi|sluzb|naklad)[^.\d]{0,80}?(\d{1,3}(?:[  .]\d{3})+|\d{3,5})\s*(?:kc|,-)")


def _apply_estate(d: dict, l: Listing) -> None:
    """Objekt detailu inzerátu (ověřeno 30. 11. 2026): priceNote, refundableDeposit, readyDate,
    usableArea, commission, tenantNotPayCommission, furnished {name}."""
    if l.deposit is None and d.get("refundableDeposit"):
        l.deposit = num(d["refundableDeposit"])
    if not l.available_from and d.get("readyDate"):
        l.available_from = str(d["readyDate"])[:10]
    if l.area_m2 is None and d.get("usableArea"):
        l.area_m2 = float(d["usableArea"])
    if d.get("commission"):
        l.extra["commission"] = num(d["commission"])
    if d.get("tenantNotPayCommission"):
        l.extra["commission"] = 0
    furnished = (d.get("furnished") or {}).get("name") if isinstance(d.get("furnished"), dict) else None
    if furnished and not furnished.startswith("-"):
        l.extra["furnished"] = furnished
    # „Vloženo“ / „Upraveno“ – staré inzeráty, které realitka jen aktualizovala, vyřadí scoring
    if d.get("since"):
        l.extra["inserted"] = str(d["since"])[:10]
    if d.get("edited"):
        l.extra["edited"] = str(d["edited"])[:10]
    note = d.get("priceNote")
    if isinstance(note, str) and note.strip():
        l.extra["price_note"] = note.strip()
        if l.charges is None:
            m = _FEE_RE.search(normalize(note))
            if m:
                l.charges = num(m.group(1))


def _scan_detail(blob: Any, l: Listing) -> None:
    best_desc = ""
    for d in walk_json(blob):
        # objekt inzerátu (ne slovník překladů, který má stejné klíče s popisky)
        if ("advertCode" in d or "usableArea" in d) and ("priceNote" in d or "readyDate" in d):
            _apply_estate(d, l)
        name = d.get("name") or d.get("title") or d.get("label")
        if isinstance(name, str) and "value" in d:
            n = normalize(name)
            val = d["value"]
            if isinstance(val, list):
                val = ", ".join(str(v.get("value", v)) if isinstance(v, dict) else str(v) for v in val)
            for needle, attr in _ITEM_MAP.items():
                if needle in n:
                    if attr == "charges" and l.charges is None:
                        l.charges = num(val)
                    elif attr == "deposit" and l.deposit is None:
                        l.deposit = num(val)
                    elif attr == "available_from" and not l.available_from and val not in (None, ""):
                        l.available_from = str(val)
                    elif attr == "area" and l.area_m2 is None and num(val):
                        l.area_m2 = float(num(val))
        for k in ("description", "text", "advertDescription"):
            v = d.get(k)
            if isinstance(v, dict):
                v = v.get("value")
            if isinstance(v, str) and len(v) > len(best_desc):
                best_desc = v
    if len(best_desc) > len(l.description):
        l.description = best_desc.strip()
    extras = []
    if l.extra.get("price_note"):
        extras.append(f"Poznámka k ceně: {l.extra['price_note']}")
    if l.extra.get("furnished"):
        extras.append(f"Vybaveno: {l.extra['furnished']}")
    if extras and not l.description.startswith(extras[0]):
        l.description = "\n".join(extras) + "\n\n" + l.description


_saved_detail = False


def enrich(l: Listing, session: requests.Session | None = None) -> Listing:
    """Detail inzerátu – popis, poplatky, kauce, datum nastěhování (z vloženého JSONu stránky)."""
    global _saved_detail
    session = session or requests.Session()
    r = session.get(l.url, headers=HEADERS, timeout=25)
    r.raise_for_status()
    if not _saved_detail:
        save_debug("sreality_detail.html", r.text)
        _saved_detail = True
    nd = _next_data(r.text)
    blobs = [nd] if nd else embedded_json(r.text)
    for b in blobs:
        _scan_detail(b, l)
    return l
