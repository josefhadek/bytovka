"""Bazoš Reality – HTML výpis https://reality.bazos.cz/pronajmu/byt/

Neověřeno proti živému webu (z mého prostředí blokované). Parser je schválně tolerantní:
nehledá konkrétní třídy, ale odkazy /inzerat/<id>/ a z textu okolního bloku vytáhne
cenu, PSČ a lokalitu. Při potížích: `python -m bytovka probe bazos` → debug/bazos_list.html.
"""
from __future__ import annotations

import logging
import re
import time

import requests
from bs4 import BeautifulSoup

from ..models import Listing
from ._common import HEADERS, area_in, charges_included, kind_in, price_in, psc_in, save_debug

log = logging.getLogger(__name__)

BASE = "https://reality.bazos.cz"
ID_RE = re.compile(r"/inzerat/(\d+)/")
PAGE_SIZE = 20


def _list_url(offset: int) -> str:
    path = "/pronajmu/byt/" + (f"{offset}/" if offset else "")
    return BASE + path


def search(cfg: dict, session: requests.Session | None = None) -> list[Listing]:
    session = session or requests.Session()
    src = cfg["sources"].get("bazos", {})
    params = {"hledat": "", "hlokalita": src.get("psc", "11000"), "humkreis": src.get("radius_km", 7),
              "cenaod": "", "cenado": cfg["search"]["max_total"], "order": ""}
    out: dict[str, Listing] = {}
    for page in range(src.get("max_pages", 3)):
        r = session.get(_list_url(page * PAGE_SIZE), params=params, headers=HEADERS, timeout=20)
        r.raise_for_status()
        if page == 0:
            save_debug("bazos_list.html", r.text)
        items = parse_list(r.text)
        new = [l for l in items if l.key not in out]
        for l in new:
            out[l.key] = l
        if len(items) < PAGE_SIZE or not new:
            break
        time.sleep(1.0)
    return list(out.values())


def _container(a) -> object:
    """Blok inzerátu: předek s třídou „inzeraty…“, jinak nejbližší předek s cenou."""
    card = a.find_parent(lambda t: t.name == "div" and any(c.startswith("inzeraty") and c != "inzeratynadpis"
                                                           for c in (t.get("class") or [])))
    if card is not None:
        return card
    node = a
    for _ in range(6):
        node = node.parent
        if node is None:
            break
        txt = node.get_text(" ", strip=True)
        if price_in(txt) and len(ID_RE.findall(str(node))) <= 3:
            return node
    return a.parent


def parse_list(html: str) -> list[Listing]:
    soup = BeautifulSoup(html, "html.parser")
    seen: set[str] = set()
    out: list[Listing] = []
    for a in soup.find_all("a", href=ID_RE):
        title = a.get_text(" ", strip=True)
        if len(title) < 8:  # odkaz z obrázku – titulek je v jiném <a>
            continue
        sid = ID_RE.search(a["href"]).group(1)
        if sid in seen:
            continue
        seen.add(sid)
        box = _container(a)
        text = box.get_text(" ", strip=True)
        loc_el = box.select_one(".inzeratylok")
        location = loc_el.get_text(" ", strip=True) if loc_el else ""
        psc = psc_in(location or text)
        if not location:
            m = re.search(r"(Praha[^\d]{0,30})", text)
            location = (m.group(1).strip() if m else "") + (f" {psc}" if psc else "")
        snippet_el = box.select_one(".popis")
        snippet = snippet_el.get_text(" ", strip=True) if snippet_el else text
        href = a["href"] if a["href"].startswith("http") else BASE + a["href"]
        out.append(Listing(
            source="bazos", source_id=sid, url=href, title=title,
            kind=kind_in(title + " " + snippet[:200]),
            rent=price_in((box.select_one(".inzeratycena") or box).get_text(" ", strip=True)),
            charges=0 if charges_included(snippet) else None,
            area_m2=area_in(title) or area_in(snippet),
            address=location, description=snippet, agency=None,
            extra={"psc": psc},
        ))
    return out


def enrich(l: Listing, session: requests.Session | None = None) -> Listing:
    session = session or requests.Session()
    r = session.get(l.url, headers=HEADERS, timeout=20)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    desc = soup.select_one(".popisdetail") or soup.select_one(".popis")
    if desc:
        l.description = desc.get_text("\n", strip=True)
        if l.charges is None and charges_included(l.description):
            l.charges = 0
    # Bazoš občas ukazuje mapu s GPS v odkazu na mapy.cz / google maps
    m = re.search(r"[?&](?:x|lon|mlon)=([\d.]+).*?[?&](?:y|lat|mlat)=([\d.]+)", r.text)
    if m and 14 < float(m.group(1)) < 15 and 49.9 < float(m.group(2)) < 50.2:
        l.lon, l.lat = float(m.group(1)), float(m.group(2))
    return l
