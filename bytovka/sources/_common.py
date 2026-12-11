"""Sdílené pomůcky pro HTML zdroje (Bazoš, Expats, UlovDomov/Livendo)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from ..geo import normalize  # noqa: F401  (re-export pro zdroje)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "cs-CZ,cs;q=0.9,en;q=0.8",
}


def num(v: Any) -> int | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    digits = re.sub(r"[^\d]", "", str(v))
    return int(digits) if digits else None


def price_in(text: str) -> int | None:
    """První částka typu „18 000 Kč“ / „18.000,-“ / „13 000 CZK“."""
    m = re.search(r"(\d{1,3}(?:[  .]\d{3})+|\d{4,6})\s*(?:Kč|CZK|,-)", text)
    return num(m.group(1)) if m else None


def area_in(text: str) -> float | None:
    m = re.search(r"(\d{1,3}(?:[.,]\d)?)\s*m(?:2|²|\b)", text)
    return float(m.group(1).replace(",", ".")) if m else None


def kind_in(text: str) -> str:
    t = normalize(text)
    if re.search(r"spolubydl|flatshare|\bpokoj\b|\broom\b|shared", t):
        return "pokoj"
    if re.search(r"1\s*\+\s*kk|garsonie|garsonk|studio", t):
        return "1+kk"
    if re.search(r"1\s*\+\s*1", t):
        return "1+1"
    if re.search(r"(?<!\d)2\s*\+\s*kk", t):
        return "2+kk"
    if re.search(r"(?<!\d)2\s*\+\s*1(?!\d)", t):
        return "2+1"
    return "jiné"


def psc_in(text: str) -> str | None:
    m = re.search(r"\b(1\d{2})\s?(\d{2})\b", text)
    return f"{m.group(1)} {m.group(2)}" if m else None


def charges_included(text: str) -> bool:
    t = normalize(text)
    return bool(re.search(
        r"(vcetne|vc\.|vc|including|incl\.?)\s*(vsech\s*)?(energi|poplatk|utilit|sluzeb|zaloh)", t))


def save_debug(name: str, content: str) -> None:
    try:
        Path("debug").mkdir(exist_ok=True)
        Path(f"debug/{name}").write_text(content, encoding="utf-8")
    except OSError:
        pass


def walk_json(obj: Any) -> Iterator[dict]:
    """Projde libovolně vnořený JSON a vrací všechny slovníky."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            yield cur
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)


def embedded_json(html: str) -> list[Any]:
    """__NEXT_DATA__, JSON-LD a podobné <script type=application/json> bloky."""
    out = []
    for m in re.finditer(r'<script[^>]*type="application/(?:ld\+)?json"[^>]*>(.*?)</script>', html, re.S):
        try:
            out.append(json.loads(m.group(1)))
        except json.JSONDecodeError:
            continue
    return out


def make_session(*, safe_to_repeat: bool = True) -> requests.Session:
    """Session, která přežije výpadek sítě (přepnutí Wi-Fi ↔ data, probuzení z uspání).

    safe_to_repeat=True: opakuje i po odeslání (čtení dat – GET i dotazovací POSTy).
    safe_to_repeat=False: opakuje jen když se vůbec nepřipojí nebo server řekne 429/502/503 –
    pro zápisy do Notionu, kde by opakování po odeslání mohlo založit duplicitní stránku.
    """
    retry = Retry(
        total=4,
        connect=4,
        read=3 if safe_to_repeat else 0,
        status=3,
        backoff_factor=2,                       # 0, 2, 4, 8 s
        status_forcelist=(429, 500, 502, 503, 504) if safe_to_repeat else (429, 502, 503),
        allowed_methods=None if safe_to_repeat else frozenset({"GET", "PATCH", "POST"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    s = requests.Session()
    adapter = HTTPAdapter(max_retries=retry)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s
