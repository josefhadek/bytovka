"""Pravidlové hodnocení 0–100 + tvrdé filtry. Laditelné v config.toml."""
from __future__ import annotations

import re
from datetime import date

from .geo import match_zone, nearest_metro, normalize
from .models import Listing

# (regex na text bez diakritiky, body, důvod)
KEYWORDS: list[tuple[str, int, str]] = [
    (r"bez provize", 5, "bez provize"),
    (r"(plne |kompletne )?vybaven", 3, "vybavený"),
    (r"pracka", 2, "pračka"),
    (r"mycka", 2, "myčka"),
    (r"balkon|lodzi|teras", 3, "balkon/lodžie/terasa"),
    (r"klidn|do dvora|tich", 2, "klidné"),
    (r"po rekonstrukci|novostavb|nove zrekonstru", 3, "po rekonstrukci/novostavba"),
]
WARNINGS: list[tuple[str, int, str]] = [
    (r"kratkodob|airbnb|na \d+ mesic", -20, "jen krátkodobě?"),
    (r"(nelze|bez moznosti|neni mozne).{0,25}trvale", -5, "nejde trvalé bydliště"),
    (r"pouze (pro )?(par|pary|zen|studentk)", -15, "jen pro pár/ženy"),
    (r"podnajem", -3, "podnájem"),
    (r"(?<!bez )provize", 0, "zmiňuje provizi – ověř výši"),
    (r"kauce.{0,20}(3|tri|trojnasob)", -3, "kauce 3 nájmy"),
]


def apply_location(l: Listing, cfg: dict) -> None:
    psc = l.extra.get("psc")
    if not psc:
        m = re.search(r"\b(1\d{2})\s?(\d{2})\b", l.address or "")
        psc = f"{m.group(1)} {m.group(2)}" if m else None
    zone = match_zone(cfg["zones"], l.lat, l.lon, l.address, psc)
    l.zone = zone["name"] if zone else None
    if l.lat is not None and l.lon is not None:
        l.metro_station, l.metro_dist_m = nearest_metro(l.lat, l.lon)


RULE_MAX = 75.0

FLATIO_FEE = re.compile(r"administrativn\w*\s+poplat\w*\D{0,15}(\d{1,3}(?:[  .]\d{3})+|\d{4,6})", re.I)


def apply_price(l: Listing, cfg: dict) -> None:
    s = cfg["search"]
    if l.rent is None:
        l.total_estimated = None
        return
    from .sources._common import charges_included  # lokální import kvůli cyklům
    if l.charges is None and charges_included(l.description):
        l.charges = 0
    # Flatio nabídky na Bezrealitky: jednorázový „administrativní poplatek“ ~ měsíční nájem navíc
    m = FLATIO_FEE.search(l.description or "")
    if m:
        l.extra["one_time_fee"] = int(re.sub(r"\D", "", m.group(1)))
    if "flatio" in normalize(l.description or ""):
        l.extra["flatio"] = True
    if l.charges is None:
        l.charges_estimated = True
        l.total_estimated = l.rent + s["default_charges"]
    else:
        l.charges_estimated = False
        l.total_estimated = l.rent + l.charges


def hard_reject(l: Listing, cfg: dict) -> str | None:
    """Vrátí důvod vyřazení, nebo None."""
    s = cfg["search"]
    if l.kind not in s["kinds"]:
        return f"typ {l.kind}"
    if l.zone is None:
        return "mimo zóny"
    addr = normalize(l.address or "")
    for part in s.get("exclude_parts", []):
        if normalize(part) in addr:
            return f"vyloučená čtvrť ({part})"
    if l.rent is None or l.rent <= 1:
        return "bez ceny / cena na dotaz"
    # u odhadnutých poplatků toleruj o 1000 víc – odhad může být přestřelený
    tolerance = 1000 if l.charges_estimated else 0
    if l.total_estimated and l.total_estimated > s["max_total"] + tolerance:
        return f"drahé ({l.total_estimated} Kč)"
    if l.metro_dist_m is not None and l.metro_dist_m > s["max_metro_m"]:
        return f"daleko od metra ({l.metro_dist_m} m)"
    if s.get("min_area_m2") and l.area_m2 and l.area_m2 < s["min_area_m2"]:
        return f"malé ({l.area_m2} m²)"
    age = listing_age_days(l)
    max_age = s.get("max_age_days", 21)
    if max_age and age is not None and age > max_age:
        d = _parse_date(l.extra["inserted"])
        return f"starý inzerát (vloženo {d.day}. {d.month}. {d.year}, jen aktualizovaný)"
    return None


def listing_age_days(l: Listing) -> int | None:
    """Kolik dní je inzerát na portálu (jen kde portál datum vložení dává – zatím Sreality)."""
    d = _parse_date(l.extra.get("inserted"))
    return (date.today() - d).days if d else None


def _parse_date(text: str | None) -> date | None:
    if not text:
        return None
    t = text.strip().lower()
    if "ihned" in t or "okamzit" in normalize(t):
        return date.today()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", t)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.search(r"(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})", t)
    if m:
        return date(int(m[3]), int(m[2]), int(m[1]))
    return None


def rule_score(l: Listing, cfg: dict) -> None:
    s = cfg["search"]
    score = 50.0
    reasons: list[str] = []

    total = l.total_estimated or 0
    if total and total <= s["target_total"]:
        score += 15
        reasons.append(f"v rozpočtu ({total:,} Kč)".replace(",", " "))
    elif total:
        over = (total - s["target_total"]) / 1000
        score -= 4 * over
        reasons.append(f"nad cílem o {int(over * 1000):,} Kč".replace(",", " "))
    if total and l.kind != "pokoj" and total < s.get("suspicious_below", 0):
        score -= 10
        reasons.append("⚠ podezřele levné – možný podvod")
    if l.charges_estimated:
        reasons.append("poplatky neuvedené – odhad")
    if l.extra.get("one_time_fee") or l.extra.get("flatio"):
        fee = l.extra.get("one_time_fee")
        score -= 8
        reasons.append("⚠ přes Flatio – jednorázový administrativní poplatek"
                       + (f" {fee:,} Kč".replace(",", " ") if fee else ""))

    zone = next((z for z in cfg["zones"] if z["name"] == l.zone), None)
    if zone:
        score += zone.get("bonus", 0)

    if l.metro_dist_m is not None:
        if l.metro_dist_m <= 400:
            score += 10
        elif l.metro_dist_m <= 700:
            score += 5
        elif l.metro_dist_m > 1000:
            score -= 5
        reasons.append(f"metro {l.metro_station} ~{l.metro_dist_m} m")

    if l.area_m2:
        if l.area_m2 >= 32:
            score += 5
        elif l.area_m2 < 22:
            score -= 5

    commission = l.extra.get("commission")
    if commission:
        score -= 6
        reasons.append(f"⚠ provize RK {commission:,} Kč".replace(",", " "))
    elif commission == 0:
        score += 3
        reasons.append("nájemce neplatí provizi")
    elif l.agency is True:
        score -= 5
        reasons.append("realitka – pravděpodobně provize")
    elif l.agency is False:
        score += 5

    text = normalize(l.description + " " + l.title)
    for pattern, pts, why in KEYWORDS:
        if re.search(pattern, text):
            score += pts
            reasons.append(why)
    for pattern, pts, why in WARNINGS:
        if re.search(pattern, text):
            score += pts
            reasons.append("⚠ " + why)

    avail = _parse_date(l.available_from)
    deadline = date.fromisoformat(s["move_in_by"]) if s.get("move_in_by") else None
    if avail and deadline and avail > deadline:
        score -= 10
        reasons.append(f"⚠ volné až od {avail.isoformat()}")

    # pravidla max 75 – zbytek (±25) přidá/ubere LLM, jinak by se nejlepší kusy slily na 100
    l.score = max(0.0, min(RULE_MAX, round(score, 1)))
    l.reasons = reasons
