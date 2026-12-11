"""LLM hodnocení inzerátu.

backend = "claude_cli"  → Claude Code (`claude -p`) na tvém předplatném, bez API klíče (výchozí)
backend = "api"         → Anthropic API s klíčem (placené zvlášť)
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess

import requests

from .models import Listing

log = logging.getLogger(__name__)

API_URL = "https://api.anthropic.com/v1/messages"

PROMPT = """Jsi pečlivý asistent, který pomáhá najít nájemní byt v Praze.

Kdo hledá:
{profile}

Inzerát ({source}):
Název: {title}
Adresa: {address}
Typ: {kind}, plocha: {area} m²
Nájem: {rent} Kč, poplatky: {charges}, kauce: {deposit}
Volné od: {available}
Nejbližší metro: {metro}
Inzerent: {agency}
Popis:
\"\"\"{description}\"\"\"

Vrať POUZE JSON bez dalšího textu:
{{
  "score_adjust": <celé číslo -25 až +25, jak moc inzerát sedí nad rámec ceny a lokality>,
  "summary": "<1–2 věty česky: co je to za byt a jestli stojí za to>",
  "red_flags": ["<krátce: podezřelé věci, skryté náklady, krátkodobost, podmínky, které nesedí>"],
  "questions": ["<max 3 otázky, které se vyplatí položit pronajímateli>"],
  "draft_message": "<krátká zdvořilá první zpráva pronajímateli česky (3–5 vět): zájem, kdo jsem, kdy se můžu nastěhovat, žádost o prohlídku; bez podpisu>"
}}"""


def build_prompt(l: Listing, cfg: dict) -> str:
    c = cfg["llm"]
    return PROMPT.format(
        profile=c.get("profile", "").strip(),
        source=l.source, title=l.title, address=l.address, kind=l.kind,
        area=l.area_m2 or "?", rent=l.rent,
        charges=(f"{l.charges} Kč" if l.charges is not None else "neuvedeno"),
        deposit=(f"{l.deposit} Kč" if l.deposit is not None else "neuvedeno"),
        available=l.available_from or "neuvedeno",
        metro=f"{l.metro_station} ~{l.metro_dist_m} m" if l.metro_station else "?",
        agency={True: "realitní kancelář", False: "majitel"}.get(l.agency, "nevím"),
        description=(l.description or "(bez popisu)")[:4000],
    )


def assess(l: Listing, cfg: dict) -> dict | None:
    backend = cfg["llm"].get("backend", "claude_cli")
    prompt = build_prompt(l, cfg)
    if backend == "claude_cli":
        return _assess_cli(prompt, cfg["llm"], l.key)
    return _assess_api(prompt, cfg["llm"], l.key)


def _assess_cli(prompt: str, c: dict, key: str) -> dict | None:
    """Claude Code v headless režimu – jede na tvém předplatném (claude login), bez API klíče."""
    cmd = [c.get("claude_bin", "claude"), "-p", "--output-format", "json"]
    if c.get("cli_model"):
        cmd += ["--model", c["cli_model"]]
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)  # ať to jistě jde přes předplatné, ne přes API účet
    try:
        proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=180, env=env)
    except FileNotFoundError:
        log.error("Příkaz `claude` nenalezen – nainstaluj Claude Code a přihlas se (`claude` → /login)")
        return None
    except subprocess.TimeoutExpired:
        log.warning("claude -p timeout pro %s", key)
        return None
    if proc.returncode != 0:
        log.warning("claude -p selhal (%s): %s", proc.returncode, (proc.stderr or proc.stdout)[:300])
        return None
    out = proc.stdout
    try:
        wrapper = json.loads(out)
        if wrapper.get("is_error"):
            log.warning("claude -p vrátil chybu: %s", str(wrapper.get("result"))[:300])
            return None
        out = wrapper.get("result", out)
    except json.JSONDecodeError:
        pass
    return parse_json(out)


def _assess_api(prompt: str, c: dict, key_name: str) -> dict | None:
    key = os.environ.get(c.get("api_key_env", "ANTHROPIC_API_KEY"))
    if not key:
        log.warning("backend=api, ale chybí klíč v %s – přeskakuji", c.get("api_key_env"))
        return None
    try:
        r = requests.post(
            API_URL,
            headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": c.get("model", "claude-haiku-5-5"), "max_tokens": 900,
                  "messages": [{"role": "user", "content": prompt}]},
            timeout=60,
        )
        r.raise_for_status()
        text = "".join(b.get("text", "") for b in r.json().get("content", []))
        return parse_json(text)
    except Exception as exc:
        log.warning("LLM hodnocení selhalo pro %s: %s", key_name, exc)
        return None


def parse_json(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    try:
        data["score_adjust"] = max(-25, min(25, int(data.get("score_adjust", 0))))
    except (TypeError, ValueError):
        data["score_adjust"] = 0
    data.setdefault("red_flags", [])
    data.setdefault("questions", [])
    return data
