"""Zápis inzerátů do Notion databáze „Inzeráty“ přes oficiální Notion API."""
from __future__ import annotations

import logging
import os
import re


from .models import Listing

log = logging.getLogger(__name__)

API = "https://api.notion.com/v1"
VERSION = "2022-06-28"
SOURCE_NAMES = {"sreality": "Sreality", "bezrealitky": "Bezrealitky", "bazos": "Bazoš",
                "expats": "Expats.cz", "ulovdomov": "UlovDomov"}


class Notion:
    def __init__(self, cfg: dict):
        c = cfg["notion"]
        token = os.environ.get(c.get("token_env", "NOTION_TOKEN"))
        if not token:
            raise RuntimeError(f"Chybí Notion token v proměnné {c.get('token_env', 'NOTION_TOKEN')}")
        self.database_id = c["database_id"]
        self.signature = cfg.get("llm", {}).get("message_signature", "")
        from .sources._common import make_session
        self.s = make_session(safe_to_repeat=False)
        self.s.headers.update({
            "Authorization": f"Bearer {token}",
            "Notion-Version": VERSION,
            "Content-Type": "application/json",
        })

    # ---------- pomocné ----------
    @staticmethod
    def _text(s: str | None) -> list[dict]:
        s = (s or "")[:1990]
        return [{"type": "text", "text": {"content": s}}] if s else []

    @staticmethod
    def _rich(s: str) -> list[dict]:
        """Podporuje *kurzívu* a **tučné** na úrovni celých úseků – stačí na podpis."""
        out = []
        for part in s.split("\n"):
            if part.startswith("**") and part.endswith("**") and len(part) > 4:
                out.append({"type": "text", "text": {"content": part[2:-2]}, "annotations": {"bold": True}})
            elif part.startswith("*") and part.endswith("*") and len(part) > 2:
                out.append({"type": "text", "text": {"content": part[1:-1]}, "annotations": {"italic": True}})
            else:
                out.append({"type": "text", "text": {"content": part[:1990]}})
            out.append({"type": "text", "text": {"content": "\n"}})
        return out[:-1] if out else []

    def _para(self, s: str) -> dict:
        return {"object": "block", "type": "paragraph", "paragraph": {"rich_text": self._text(s)}}

    def _heading(self, s: str) -> dict:
        return {"object": "block", "type": "heading_3", "heading_3": {"rich_text": self._text(s)}}

    def _bullets(self, items: list[str]) -> list[dict]:
        return [{"object": "block", "type": "bulleted_list_item",
                 "bulleted_list_item": {"rich_text": self._text(i)}} for i in items if i]

    # ---------- API ----------
    def properties(self, l: Listing) -> dict:
        llm = l.llm or {}
        warnings = [r for r in l.reasons if r.startswith("⚠")] + [f"⚠ {f}" for f in llm.get("red_flags", [])]
        props = {
            "Název": {"title": self._text(l.title or f"{l.kind} {l.address}")},
            "Odkaz": {"url": l.url},
            "Skóre": {"number": l.score},
            "Celkem/měs": {"number": l.total_estimated},
            "Nájem": {"number": l.rent},
            "Poplatky": {"number": l.charges},
            "Poplatky odhad": {"checkbox": l.charges_estimated},
            "Kauce": {"number": l.deposit},
            "Typ": {"select": {"name": l.kind}},
            "Plocha m2": {"number": l.area_m2},
            "Metro": {"rich_text": self._text(l.metro_station)},
            "Metro m": {"number": l.metro_dist_m},
            "Adresa": {"rich_text": self._text(l.address)},
            "Dostupné od": {"rich_text": self._text(l.available_from)},
            "Inzerent": {"select": {"name": {True: "Realitka", False: "Majitel"}.get(l.agency, "?")}},
            "Zdroj": {"select": {"name": SOURCE_NAMES.get(l.source, l.source)}},
            "Shrnutí": {"rich_text": self._text(llm.get("summary") or "; ".join(l.reasons))},
            "Varování": {"rich_text": self._text("\n".join(warnings))},
            "Klíč": {"rich_text": self._text(l.key)},
            "Jednorázový poplatek": {"number": l.extra.get("one_time_fee")},
        }
        if l.zone:
            props["Zóna"] = {"select": {"name": l.zone}}
        return props

    def children(self, l: Listing) -> list[dict]:
        llm = l.llm or {}
        blocks: list[dict] = []
        if l.reasons:
            blocks.append(self._heading("Proč takové skóre"))
            blocks += self._bullets(l.reasons)
        if llm.get("questions"):
            blocks.append(self._heading("Na co se zeptat"))
            blocks += self._bullets(llm["questions"])
        if llm.get("draft_message"):
            msg = llm["draft_message"].strip()
            if self.signature:
                msg += "\n\n" + self.signature
            blocks.append(self._heading("Návrh první zprávy"))
            blocks.append({"object": "block", "type": "quote", "quote": {"rich_text": self._rich(msg)}})
        if l.description:
            blocks.append(self._heading("Popis z inzerátu"))
            desc = l.description
            for i in range(0, min(len(desc), 1900 * 8), 1900):
                blocks.append(self._para(desc[i:i + 1900]))
        return blocks[:95]

    def create(self, l: Listing) -> str:
        body = {
            "parent": {"database_id": self.database_id},
            "properties": self.properties(l),
            "children": self.children(l),
        }
        r = self.s.post(f"{API}/pages", json=body, timeout=30)
        if r.status_code >= 400:
            raise RuntimeError(f"Notion {r.status_code}: {r.text[:400]}")
        return r.json()["id"]

    def update_price(self, page_id: str, l: Listing, old_total: int | None) -> None:
        note = f"⬇ Zlevněno z {old_total} na {l.total_estimated} Kč" if old_total else "Změna ceny"
        props = {
            "Nájem": {"number": l.rent},
            "Celkem/měs": {"number": l.total_estimated},
            "Varování": {"rich_text": self._text(note)},
        }
        r = self.s.patch(f"{API}/pages/{page_id}", json={"properties": props}, timeout=30)
        if r.status_code >= 400:
            log.warning("Notion update ceny selhal: %s", r.text[:300])

    def check(self) -> dict:
        r = self.s.get(f"{API}/databases/{self.database_id}", timeout=20)
        if r.status_code >= 400:
            raise RuntimeError(f"Notion {r.status_code}: {r.text[:400]}")
        return r.json()


# ---------- založení databáze (python -m bytovka setup-notion <stránka>) ----------
STAV = ["Nový", "Zajímá mě", "Napsáno", "Prohlídka", "Beru", "Zamítnuto"]
TYPY = ["1+kk", "1+1", "2+kk", "2+1", "pokoj", "jiné"]


def _opts(names: list[str]) -> dict:
    return {"select": {"options": [{"name": n} for n in names]}}


def page_id_from(text: str) -> str:
    """Z URL nebo ID stránky vytáhne 32znakové ID (je vždy na konci posledního úseku cesty)."""
    last = text.strip().split("?")[0].split("#")[0].rstrip("/").split("/")[-1].replace("-", "")
    pid = last[-32:]
    if len(pid) != 32 or not re.fullmatch(r"[0-9a-fA-F]{32}", pid):
        raise ValueError(f"V „{text}“ nevidím ID Notion stránky")
    return pid.lower()


def create_database(cfg: dict, parent: str) -> str:
    """Založí databázi „Inzeráty“ se všemi sloupci pod danou stránkou. Vrátí její ID."""
    from .sources._common import make_session
    c = cfg["notion"]
    token = os.environ.get(c.get("token_env", "NOTION_TOKEN"))
    if not token:
        raise RuntimeError(f"Chybí Notion token v proměnné {c.get('token_env', 'NOTION_TOKEN')} (.env)")
    zones = [z["name"] for z in cfg.get("zones", [])]
    props = {
        "Název": {"title": {}},
        "Stav": _opts(STAV),
        "Skóre": {"number": {}},
        "Celkem/měs": {"number": {}},
        "Nájem": {"number": {}},
        "Poplatky": {"number": {}},
        "Poplatky odhad": {"checkbox": {}},
        "Kauce": {"number": {}},
        "Jednorázový poplatek": {"number": {}},
        "Typ": _opts(TYPY),
        "Zóna": _opts(zones),
        "Plocha m2": {"number": {}},
        "Metro": {"rich_text": {}},
        "Metro m": {"number": {}},
        "Adresa": {"rich_text": {}},
        "Dostupné od": {"rich_text": {}},
        "Inzerent": _opts(["Majitel", "Realitka", "?"]),
        "Zdroj": _opts(list(SOURCE_NAMES.values())),
        "Odkaz": {"url": {}},
        "Shrnutí": {"rich_text": {}},
        "Varování": {"rich_text": {}},
        "Klíč": {"rich_text": {}},
        "Nalezeno": {"created_time": {}},
    }
    body = {
        "parent": {"type": "page_id", "page_id": page_id_from(parent)},
        "title": [{"type": "text", "text": {"content": "Inzeráty"}}],
        "description": [{"type": "text", "text": {"content": "Plní automaticky bytovka. Stav měň ručně."}}],
        "properties": props,
    }
    s = make_session(safe_to_repeat=False)
    r = s.post(f"{API}/databases", json=body, timeout=30, headers={
        "Authorization": f"Bearer {token}", "Notion-Version": VERSION, "Content-Type": "application/json"})
    if r.status_code >= 400:
        raise RuntimeError(f"Notion {r.status_code}: {r.text[:400]}")
    return r.json()["id"].replace("-", "")
