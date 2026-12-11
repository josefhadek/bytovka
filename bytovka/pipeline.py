"""Jeden běh: stáhnout → filtrovat → obohatit → ohodnotit → uložit → Notion → push."""
from __future__ import annotations

import json
import logging
import time

import requests

from . import llm, push, scoring
from .models import Listing
from .sources import bazos, bezrealitky, expats, sreality, ulovdomov
from .sources._common import make_session
from .store import Store, same_flat

log = logging.getLogger(__name__)

SOURCES = {
    "sreality": sreality,
    "bezrealitky": bezrealitky,
    "bazos": bazos,
    "expats": expats,
    "ulovdomov": ulovdomov,
}


def fetch_all(cfg: dict, session: requests.Session) -> list[Listing]:
    out: list[Listing] = []
    for name, mod in SOURCES.items():
        if not cfg["sources"].get(name, {}).get("enabled", False):
            continue
        try:
            items = mod.search(cfg, session)
            log.info("%s: %d inzerátů", name, len(items))
            out += items
        except Exception as exc:
            log.error("%s: stahování selhalo: %s (spusť `python -m bytovka probe`)", name, exc)
    return out


def run_once(cfg: dict, *, dry_run: bool = False, use_llm: bool = True, notion=None) -> dict:
    store = Store(cfg["run"]["db_path"])
    session = make_session()
    stats = {"fetched": 0, "new": 0, "saved": 0, "rejected": 0, "duplicate": 0, "price_drop": 0, "llm": 0}

    listings = fetch_all(cfg, session)
    stats["fetched"] = len(listings)
    llm_budget = cfg.get("llm", {}).get("max_per_run", 25)
    saved: list[Listing] = []
    candidates: list[Listing] = []

    for l in listings:
        scoring.apply_location(l, cfg)
        scoring.apply_price(l, cfg)
        known = store.get(l.key)

        if known:
            store.touch(l.key, l.rent)
            # zlevnění u inzerátu, který už v Notionu je
            if (known["status"] == "saved" and l.rent and known["rent"] and l.rent < known["rent"] - 300):
                old_total = known["total"]
                if known["data"]:
                    old = json.loads(known["data"])
                    l.charges = l.charges if l.charges is not None else old.get("charges")
                    scoring.apply_price(l, cfg)
                stats["price_drop"] += 1
                log.info("Zlevněno: %s %s → %s", l.key, old_total, l.total_estimated)
                if not dry_run and notion and known["notion_page_id"]:
                    notion.update_price(known["notion_page_id"], l, old_total)
                store.update_price(l.key, l.rent, l.total_estimated or l.rent)
            continue

        stats["new"] += 1
        reason = scoring.hard_reject(l, cfg)
        if reason:
            stats["rejected"] += 1
            if not dry_run:
                store.save(l, "rejected", reason)
            continue

        if _is_duplicate(l, store, candidates, stats, dry_run):
            continue

        # detail jen u inzerátů, které prošly – šetří requesty
        mod = SOURCES.get(l.source)
        if hasattr(mod, "enrich"):
            try:
                mod.enrich(l, session)
                time.sleep(0.8)
            except Exception as exc:
                log.warning("%s detail %s selhal: %s", l.source, l.source_id, exc)
            scoring.apply_location(l, cfg)  # detail mohl doplnit GPS/adresu
            scoring.apply_price(l, cfg)
            reason = scoring.hard_reject(l, cfg)
            if reason:
                stats["rejected"] += 1
                if not dry_run:
                    store.save(l, "rejected", reason)
                continue
            # detail doplnil plochu/GPS/adresu → druhá kontrola duplicit
            if _is_duplicate(l, store, candidates, stats, dry_run):
                continue

        scoring.rule_score(l, cfg)
        candidates.append(l)

    # LLM dostanou nejdřív nejlépe hodnocené – při prvním běhu je inzerátů hodně
    c = cfg.get("llm", {})
    for l in sorted(candidates, key=lambda x: -x.score):
        if use_llm and c.get("enabled") and llm_budget > 0 and l.score >= c.get("min_rule_score", 0):
            res = llm.assess(l, cfg)
            llm_budget -= 1
            if res:
                stats["llm"] += 1
                l.llm = res
                l.score = max(0.0, min(100.0, l.score + res.get("score_adjust", 0)))

        if dry_run:
            saved.append(l)
            stats["saved"] += 1
            continue

        page_id = None
        if notion:
            try:
                page_id = notion.create(l)
            except Exception as exc:
                # neuložíme jako 'saved', ať se to příště zkusí znovu
                log.error("Notion zápis selhal pro %s: %s", l.key, exc)
                continue
        store.save(l, "saved", notion_page_id=page_id)
        push.send(l, cfg)
        saved.append(l)
        stats["saved"] += 1

    for l in sorted(saved, key=lambda x: -x.score):
        log.info("%5.1f  %-5s %-18s %6s Kč  %s", l.score, l.kind, l.zone or "-", l.total_estimated, l.url)
    log.info("Hotovo: %s", stats)
    return stats


def _is_duplicate(l: Listing, store: Store, candidates: list, stats: dict, dry_run: bool) -> bool:
    dup = store.find_duplicate(l) or next(
        (c.key for c in candidates if c.key != l.key and same_flat(l, c)), None)
    if not dup:
        return False
    stats["duplicate"] += 1
    log.info("Duplicita: %s = %s", l.key, dup)
    if not dry_run:
        store.save(l, "duplicate", f"stejný jako {dup}")
    return True
