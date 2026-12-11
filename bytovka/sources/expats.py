"""Expats.cz Prague Real Estate – https://www.expats.cz/praguerealestate/apartments/for-rent/prague-region

Neověřeno proti živému webu. Detail inzerátu má tvar
/praguerealestate/for-rent/apartments/<id>-<slug>, titulek „Apartment for rent, Flatshare, 10m2“,
lokalitu „Za Pohořelcem, Praha 6 - Střešovice“ a cenu „13 000 CZK / month, excluding utility fees“.
Parser hledá tyhle vzory v textu, ne konkrétní CSS třídy.
"""
from __future__ import annotations

import logging
import re
import time

import requests
from bs4 import BeautifulSoup

from ..models import Listing
from ._common import HEADERS, area_in, charges_included, kind_in, price_in, save_debug

log = logging.getLogger(__name__)

BASE = "https://www.expats.cz"
# výpis: /praguerealestate/apartments/for-rent/prague-region, další stránky …/prague-region/2, /3 …
LIST = BASE + "/praguerealestate/apartments/for-rent/prague-region"
ID_RE = re.compile(r"/praguerealestate/for-rent/apartments/(\d+)-([\w-]+)")
LOC_RE = re.compile(r"(?:([^,\n]{2,40}),\s*)?(Praha\s*\d{1,2}\s*-\s*[A-ZÁ-Ž][\wÁ-ž ]+?)(?=\s*(?:\d|CZK|$|\n|Make|Price))")


def _kind(slug: str, text: str) -> str:
    # slug typu „1-plus-kk-studio-in-prague“, „2-plus-1-1-bedroom-in-prague“, „room-flatshare-in-prague“
    s = slug.replace("-plus-", "+").replace("-", " ")
    k = kind_in(s)
    return k if k != "jiné" else kind_in(text[:200])


def search(cfg: dict, session: requests.Session | None = None) -> list[Listing]:
    session = session or requests.Session()
    src = cfg["sources"].get("expats", {})
    out: dict[str, Listing] = {}
    for page in range(1, src.get("max_pages", 3) + 1):
        url = src.get("url", LIST).rstrip("/") + (f"/{page}" if page > 1 else "")
        r = session.get(url, headers=HEADERS, timeout=20)
        r.raise_for_status()
        if page == 1:
            save_debug("expats_list.html", r.text)
        items = parse_list(r.text)
        new = [l for l in items if l.key not in out]
        for l in new:
            out[l.key] = l
        if not new:
            break
        time.sleep(1.0)
    return list(out.values())


def _container(a):
    node = a
    for _ in range(6):
        if node.parent is None:
            break
        node = node.parent
        if price_in(node.get_text(" ", strip=True)) and len(set(ID_RE.findall(str(node)))) <= 1:
            return node
    return a.parent


def parse_list(html: str) -> list[Listing]:
    soup = BeautifulSoup(html, "html.parser")
    out: dict[str, Listing] = {}
    for a in soup.find_all("a", href=ID_RE):
        m = ID_RE.search(a["href"])
        sid, slug = m.group(1), m.group(2)
        if sid in out:
            continue
        box = _container(a)
        text = box.get_text("\n", strip=True)
        loc = LOC_RE.search(text)
        address = ", ".join(p for p in (loc.group(1), loc.group(2)) if p).strip() if loc else ""
        heading = next((h.get_text(" ", strip=True) for h in box.find_all(["h2", "h3", "h4"])), "") \
            or a.get_text(" ", strip=True) or slug.replace("-", " ")
        href = a["href"] if a["href"].startswith("http") else BASE + a["href"]
        no_fee = bool(re.search(r"no (agency )?(fee|commission)|bez provize", text, re.I))
        out[sid] = Listing(
            source="expats", source_id=sid, url=href, title=heading,
            kind=_kind(slug, heading + " " + text),
            rent=price_in(text),
            charges=0 if charges_included(text) else None,
            area_m2=area_in(heading) or area_in(text),
            address=address, description=text[:1500],
            agency=False if no_fee else True,
        )
    return list(out.values())


def enrich(l: Listing, session: requests.Session | None = None) -> Listing:
    session = session or requests.Session()
    r = session.get(l.url, headers=HEADERS, timeout=20)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    main = soup.find("main") or soup.body or soup
    text = main.get_text("\n", strip=True)
    # vlastní popis je mezi „Make Enquiry“ a kontaktem/parametry – zbytek je menu webu
    m = re.search(r"Make Enquiry\s*(.+?)(?:Reveal phone number|Send me an offer|Energy Rating|TIP: This is)", text, re.S)
    l.description = (m.group(1) if m else text)[:6000].strip()
    if l.charges is None and charges_included(text):
        l.charges = 0
    if not l.address:
        loc = LOC_RE.search(text)
        if loc:
            l.address = ", ".join(p for p in (loc.group(1), loc.group(2)) if p)
    m = re.search(r"Available(?: from)?:?\s*([A-Z][a-z]+ \d{1,2},? \d{4}|\d{1,2}\.\s?\d{1,2}\.\s?\d{4})", text)
    if m:
        l.available_from = m.group(1)
    g = re.search(r'"?(?:lat|latitude)"?\s*[:=]\s*"?(50\.\d+)"?.{0,80}?"?(?:lng|lon|longitude)"?\s*[:=]\s*"?(14\.\d+)',
                  r.text, re.S)
    if g:
        l.lat, l.lon = float(g.group(1)), float(g.group(2))
    return l
