"""Bezrealitky – veřejné GraphQL API na api.bezrealitky.cz.

API není dokumentované. Když přejmenují nebo zruší pole, server vrátí chybu
"Cannot query field X". V tom případě pole z dotazu automaticky vyhodíme a zkusíme znovu,
takže běh nespadne, jen přijdeme o tu jednu informaci.
"""
from __future__ import annotations

import json
import logging
import re

import requests

from ..models import Listing

log = logging.getLogger(__name__)

ENDPOINT = "https://api.bezrealitky.cz/graphql/"

DISPOSITIONS = {"1+kk": ["DISP_1_KK", "GARSONIERA"], "1+1": ["DISP_1_1"], "2+kk": ["DISP_2_KK"], "2+1": ["DISP_2_1"]}
DISP_TO_KIND = {"DISP_1_KK": "1+kk", "GARSONIERA": "1+kk", "DISP_1_1": "1+1", "DISP_2_KK": "2+kk", "DISP_2_1": "2+1"}

# Jedno pole na řádek – kvůli automatickému odstraňování nefunkčních polí.
FIELDS = [
    "id",
    "uri",
    "disposition",
    "surface",
    "price",
    "charges",
    "deposit",
    "currency",
    "availableFrom",
    "address(locale: CS)",
    "gps { lat lng }",
    "description",                 # bez (locale: CS) – API ho u description nebere
    "imageAltText(locale: CS)",
]

# Argumenty vkládáme přímo do dotazu (ne přes $proměnné) – nemusíme pak znát
# interní názvy GraphQL typů, které se můžou měnit.
QUERY_TMPL = """
query {
  listAdverts(%s) {
    totalCount
    list {
%s
    }
  }
}
"""

ENUM_ARGS = {"offerType", "estateType", "disposition", "order"}


def _gql_args(variables: dict) -> str:
    parts = []
    for k, v in variables.items():
        if isinstance(v, list):
            items = [x if k in ENUM_ARGS else json.dumps(x) for x in v]
            parts.append(f"{k}: [{', '.join(items)}]")
        elif k in ENUM_ARGS:
            parts.append(f"{k}: {v}")
        else:
            parts.append(f"{k}: {json.dumps(v)}")
    return ", ".join(parts)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36",
    "Content-Type": "application/json",
    "Origin": "https://www.bezrealitky.cz",
}

_BAD_FIELD = re.compile(r'Cannot query field ["\'](\w+)["\']')
_BAD_ARG = re.compile(r'Unknown argument ["\'](\w+)["\'] on field ["\'](\w+)["\']')


def _build_query(fields: list[str], variables: dict) -> str:
    return QUERY_TMPL % (_gql_args(variables), "\n".join("      " + f for f in fields))


def _post(session: requests.Session, fields: list[str], variables: dict) -> dict:
    """Pošle dotaz; nefunkční pole/argumenty odebere a zkusí znovu (max 6×)."""
    original, fields = fields, list(fields)
    for _ in range(6):
        r = session.post(ENDPOINT, json={"query": _build_query(fields, variables)},
                         headers=HEADERS, timeout=20)
        r.raise_for_status()
        body = r.json()
        errors = body.get("errors") or []
        bad = [m.group(1) for e in errors if (m := _BAD_FIELD.search(e.get("message", "")))]
        if bad:
            log.warning("bezrealitky: API nezná pole %s – vynechávám", bad)
            fields = [f for f in fields if f.split("(")[0].split(" ")[0] not in bad]
            continue
        bad_args = [m.group(2) for e in errors if (m := _BAD_ARG.search(e.get("message", "")))]
        if bad_args:
            log.info("bezrealitky: pole %s nebere argumenty – posílám bez nich", bad_args)
            fields = [f.split("(")[0] if f.split("(")[0] in bad_args else f for f in fields]
            continue
        if errors:
            raise RuntimeError(f"bezrealitky GraphQL chyba: {errors[:2]}")
        if original is FIELDS and fields != FIELDS:
            FIELDS[:] = fields  # opravený seznam polí si pamatujeme pro další dotazy v běhu
        return body["data"]
    raise RuntimeError("bezrealitky: příliš mnoho nefunkčních polí, zkontroluj FIELDS")


def _is_shared(a: dict) -> bool:
    from ._common import normalize
    text = normalize(f"{a.get('description') or ''} {a.get('imageAltText') or ''}")
    return bool(re.search(r"spolubydl|pronajem pokoj|volny pokoj|pokoj k pronajmu", text))


def search(cfg: dict, session: requests.Session | None = None) -> list[Listing]:
    session = session or requests.Session()
    kinds = cfg["search"]["kinds"]
    src = cfg["sources"]["bezrealitky"]
    base = {
        "offerType": ["PRONAJEM"],
        "estateType": ["BYT"],
        "regionOsmIds": [src.get("region_osm_id", "R435514")],  # Praha
        "priceTo": cfg["search"]["max_total"],
        "limit": 60,
        "offset": 0,
        "order": "TIMEORDER_DESC",
    }
    queries = []
    disp = [d for k in kinds for d in DISPOSITIONS.get(k, [])]
    if disp:
        queries.append(({**base, "disposition": disp}, False))
    if "pokoj" in kinds:
        # spolubydlení: velké byty s cenou za pokoj → bez filtru dispozice, pak podle textu
        queries.append((dict(base), True))

    out: dict[str, Listing] = {}
    for variables, shared_only in queries:
        for page in range(src.get("max_pages", 3)):
            variables["offset"] = page * variables["limit"]
            data = _post(session, FIELDS, variables)
            items = (data.get("listAdverts") or {}).get("list") or []
            for a in items:
                if shared_only and not _is_shared(a):
                    continue
                try:
                    l = parse_item(a)
                    if shared_only:
                        l.kind = "pokoj"
                        l.title = l.title.replace("Pronájem bytu", "Spolubydlení – pokoj v bytě")
                    out.setdefault(l.key, l)
                except Exception as exc:
                    log.warning("bezrealitky: nelze parsovat %s: %s", a.get("id"), exc)
            if len(items) < variables["limit"]:
                break
    return list(out.values())


def _fmt_date(v) -> str | None:
    """availableFrom chodí jako unix timestamp nebo ISO řetězec."""
    if not v:
        return None
    if isinstance(v, (int, float)) or str(v).isdigit():
        from datetime import datetime, timezone
        ts = int(v)
        if ts > 10**11:  # milisekundy
            ts //= 1000
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    return str(v)[:10]


def parse_item(a: dict) -> Listing:
    gps = a.get("gps") or {}
    kind = DISP_TO_KIND.get(a.get("disposition") or "", "jiné")
    uri = a.get("uri") or a["id"]
    surface = a.get("surface")
    title = f"Pronájem bytu {kind}" + (f" {surface} m²" if surface else "")
    return Listing(
        source="bezrealitky",
        source_id=str(a["id"]),
        url=f"https://www.bezrealitky.cz/nemovitosti-byty-domy/{uri}",
        title=title,
        kind=kind,
        rent=a.get("price"),
        charges=a.get("charges"),
        deposit=a.get("deposit"),
        area_m2=float(surface) if surface else None,
        address=a.get("address") or "",
        lat=gps.get("lat"),
        lon=gps.get("lng"),
        description=(a.get("description") or "").strip(),
        available_from=_fmt_date(a.get("availableFrom")),
        agency=False,  # Bezrealitky = přímo od majitele
    )
