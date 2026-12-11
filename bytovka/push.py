"""Volitelný okamžitý push pro top inzeráty (Notion sám notifikace na nové řádky nedělá)."""
from __future__ import annotations

import logging
import os

import requests

from .models import Listing

log = logging.getLogger(__name__)


def send(l: Listing, cfg: dict) -> None:
    c = cfg.get("push", {})
    provider = c.get("provider", "none")
    if provider == "none" or l.score < c.get("min_score", 75):
        return
    title = f"{l.score:.0f} | {l.kind} {l.zone or ''} | {l.total_estimated} Kč"
    body = f"{l.address}\n{l.metro_station or ''} {l.metro_dist_m or ''} m\n" + \
           ((l.llm or {}).get("summary") or "; ".join(l.reasons[:4]))
    try:
        if provider == "ntfy" and c.get("ntfy_topic"):
            # JSON publikace – kvůli diakritice v titulku (hlavičky HTTP UTF-8 neumí spolehlivě)
            requests.post("https://ntfy.sh/", json={
                "topic": c["ntfy_topic"], "title": title, "message": body,
                "click": l.url, "priority": 4, "tags": ["house"]}, timeout=15)
        elif provider == "slack":
            hook = os.environ.get(c.get("slack_webhook_env", "SLACK_WEBHOOK_URL"))
            if hook:
                requests.post(hook, json={"text": f"*{title}*\n{body}\n<{l.url}|Otevřít inzerát>"}, timeout=15)
    except Exception as exc:
        log.warning("push selhal: %s", exc)
