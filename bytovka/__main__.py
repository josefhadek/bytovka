"""CLI:  python -m bytovka <příkaz>

  run          jeden běh (do Notionu)
  loop         běží pořád, každých N minut
  dry          jeden běh bez zápisu (vypíše, co by uložil)
  probe [zdroj] otestuje portály (sreality, bezrealitky, bazos, expats, ulovdomov)
  check        ověří Notion token, přístup k databázi a `claude -p`
  setup-notion <odkaz na stránku>  založí v Notionu databázi Inzeráty a zapíše její ID do configu
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import requests

from . import pipeline

log = logging.getLogger("bytovka")


def load_env(path: Path) -> None:
    """Minimalistické načtení .env (KEY=VALUE), bez další závislosti."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def load_config(path: str) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def make_notion(cfg: dict):
    if not cfg.get("notion", {}).get("enabled"):
        return None
    from .notion import Notion
    return Notion(cfg)


def cmd_probe(cfg: dict, only: str | None) -> int:
    from .scoring import apply_location, apply_price
    s = requests.Session()
    ok = True
    Path("debug").mkdir(exist_ok=True)
    for name, mod in pipeline.SOURCES.items():
        if only and name != only:
            continue
        src_cfg = {**cfg.get("sources", {}).get(name, {}), "max_pages": 1}
        try:
            items = mod.search({**cfg, "sources": {**cfg["sources"], name: src_cfg}}, s)
        except Exception as exc:
            ok = False
            print(f"✘ {name}: {exc}")
            continue
        for l in items:
            apply_location(l, cfg)
            apply_price(l, cfg)
        in_zone = [l for l in items if l.zone]
        print(f"{'✔' if items else '⚠'} {name}: {len(items)} inzerátů, z toho v zónách {len(in_zone)}")
        if not items:
            ok = False
            print(f"  → pošli mi soubor debug/{name}_list.html (pokud existuje) nebo tenhle výstup")
            continue
        first = (in_zone or items)[0]
        if hasattr(mod, "enrich"):
            try:
                mod.enrich(first, s)
                apply_location(first, cfg)
                apply_price(first, cfg)
            except Exception as exc:
                print(f"  ⚠ detail selhal: {exc}")
        d = {k: v for k, v in first.to_dict().items()
             if k not in ("extra", "reasons", "llm", "score") and v not in (None, "", [], {})}
        d["description"] = (d.get("description") or "")[:160]
        print(json.dumps(d, ensure_ascii=False, indent=2, default=str))
        missing = [f for f in ("rent", "address") if getattr(first, f) in (None, "")]
        if all(l.kind == "jiné" for l in items):
            missing.append("kind")
        if missing:
            print(f"  ⚠ chybí/nesedí {missing} – web se možná změnil")
        kinds = {}
        for l in items:
            kinds[l.kind] = kinds.get(l.kind, 0) + 1
        print(f"  typy: {kinds}")
        Path(f"debug/{name}_sample.json").write_text(
            json.dumps([l.to_dict() for l in items[:10]], ensure_ascii=False, indent=2, default=str))
    return 0 if ok else 1


def cmd_check(cfg: dict) -> int:
    ok = True
    try:
        n = make_notion(cfg)
        if n:
            db = n.check()
            title = "".join(t.get("plain_text", "") for t in db.get("title", []))
            print(f"✔ Notion: databáze „{title}“ dostupná")
    except Exception as exc:
        ok = False
        print(f"✘ Notion: {exc}\n  → integraci musíš na stránce s databází přidat přes ••• → Connections")
    c = cfg.get("llm", {})
    if c.get("enabled") and c.get("backend", "claude_cli") == "claude_cli":
        binp = shutil.which(c.get("claude_bin", "claude"))
        if not binp:
            ok = False
            print("✘ claude: příkaz nenalezen – nainstaluj Claude Code a přihlas se")
        else:
            env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
            p = subprocess.run([binp, "-p", "--output-format", "json", "--model", c.get("cli_model", "haiku")],
                               input='Odpověz jen JSONem {"ok": true}', capture_output=True, text=True,
                               timeout=120, env=env)
            if p.returncode == 0:
                print(f"✔ claude -p funguje ({binp})")
            else:
                ok = False
                print(f"✘ claude -p: {(p.stderr or p.stdout)[:300]}")
    return 0 if ok else 1


def cmd_setup_notion(cfg: dict, config_path: str, parent: str | None) -> int:
    from .notion import create_database
    if not parent:
        print("Použití: python -m bytovka setup-notion <odkaz na Notion stránku>\n"
              "Stránku nejdřív propoj s integrací (••• → Connections).")
        return 2
    if cfg.get("notion", {}).get("database_id"):
        print(f"⚠ V configu už je database_id = {cfg['notion']['database_id']}, nic nezakládám.")
        return 1
    db_id = create_database(cfg, parent)
    path = Path(config_path)
    text = path.read_text(encoding="utf-8")
    new, n = re.subn(r'^database_id\s*=\s*""', f'database_id = "{db_id}"', text, count=1, flags=re.M)
    if n:
        path.write_text(new, encoding="utf-8")
        print(f"✔ Databáze Inzeráty založena a zapsána do {path}: {db_id}")
    else:
        print(f"✔ Databáze Inzeráty založena. Doplň do [notion] v {path}: database_id = \"{db_id}\"")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="bytovka")
    ap.add_argument("command", choices=["run", "loop", "dry", "probe", "check", "setup-notion"])
    ap.add_argument("source", nargs="?", help="probe: jeden zdroj; setup-notion: odkaz na stránku")
    ap.add_argument("-c", "--config", default="config.toml")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    load_env(Path(a.config).resolve().parent / ".env")
    cfg = load_config(a.config)

    if a.command == "probe":
        return cmd_probe(cfg, a.source)
    if a.command == "check":
        return cmd_check(cfg)
    if a.command == "setup-notion":
        return cmd_setup_notion(cfg, a.config, a.source)
    if a.command == "dry":
        pipeline.run_once(cfg, dry_run=True, use_llm=not a.no_llm)
        return 0

    notion = make_notion(cfg)
    if a.command == "run":
        pipeline.run_once(cfg, use_llm=not a.no_llm, notion=notion)
        return 0

    interval = cfg["run"].get("interval_minutes", 10) * 60
    while True:
        try:
            pipeline.run_once(cfg, use_llm=not a.no_llm, notion=notion)
        except Exception:
            log.exception("běh selhal")
        time.sleep(interval + random.randint(-60, 60))  # trocha náhody, ať to nevypadá jako bot


if __name__ == "__main__":
    sys.exit(main())
