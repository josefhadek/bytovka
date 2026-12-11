# bytovka – hlídač pronájmů v Praze

Každých ~10 minut projde **Sreality, Bezrealitky, Bazoš, Expats.cz a UlovDomov**, vyhodí, co nesedí (lokalita, cena, metro),
nové inzeráty ohodnotí, nechá **Claude** napsat shrnutí, varování a návrh první zprávy
a uloží je do tvé Notion databáze **Inzeráty**.

```
Sreality ────┐
Bezrealitky ─┤                   ┌─ zóna (GPS / čtvrť / PSČ) + nejbližší metro
Bazoš ───────┼─► nové inzeráty ──┤─ cena vč. energií (≤ 25k), Flatio poplatky ─► skóre ─► claude -p ─► Notion
Expats.cz ───┤   (SQLite)        └─ duplicity mezi portály                          (top N)        (+ push)
UlovDomov ───┘
```

LLM běží přes **Claude Code na tvém předplatném** (`claude -p`), žádný API klíč.
Do Clauda jdou jen nové inzeráty, které prošly filtry, max 25 na jeden běh.

## Instalace (cca 10 minut)

```bash
cd bytovka
python3 -m venv .venv && source .venv/bin/activate   # Python 3.11+
pip install -r requirements.txt
cp config.example.toml config.toml
cp .env.example .env
```

### 1. Notion
1. https://www.notion.so/profile/integrations → **New integration** → typ *Internal*, název „bytovka“.
2. Zkopíruj *Internal Integration Secret* do `.env` jako `NOTION_TOKEN=...`.
3. V Notionu si založ prázdnou stránku (třeba „Pronájem“) → `•••` → **Connections** → přidej „bytovka“.
4. Založ databázi a zapiš její ID do configu jedním příkazem:
   ```bash
   python -m bytovka setup-notion "https://www.notion.so/…odkaz-na-tu-stranku…"
   ```
   Sloupec *Stav* vznikne jako výběr (select). Kdo chce výchozí „Nový“ a skupiny To do / Hotovo,
   přepne ho v Notionu na typ **Status**. Agent do Stavu nikdy nezapisuje, takže na tom nezáleží.

### 2. Claude Code
Pokud ho ještě nemáš: nainstaluj Claude Code, spusť `claude` a přihlas se svým účtem (`/login`).
`bytovka` ho volá jako `claude -p --model haiku`. Proměnnou `ANTHROPIC_API_KEY` schválně maže,
aby to šlo vždycky přes předplatné.

### 3. Ověření
```bash
python -m bytovka check     # Notion + claude -p
python -m bytovka probe     # všechny portály; nebo jeden: probe bazos
python -m bytovka dry       # celý běh bez zápisu, vypíše, co by uložil
```
Žádný z portálů nemá oficiální API, takže se parsery občas rozbijí, když portál změní web.

| zdroj | jak |
|---|---|
| Sreality | data vložená ve stránce hledání (`__NEXT_DATA__`) + detail inzerátu |
| Bezrealitky | jejich GraphQL, nefunkční pole a argumenty vynechá samo |
| Bazoš | HTML výpis + detail |
| Expats.cz | HTML výpis + detail |
| UlovDomov | jejich JSON API (výřez mapy kolem zón) |

Když `probe` u některého zdroje hlásí ⚠ nebo ✘, podívej se do `debug/` (`*_list.html`, `*_sample.json`).
Rozbitý zdroj neshodí ostatní, jen se zaloguje. Vypneš ho přes `enabled = false`.

### 4. První běh a spouštění
```bash
python -m bytovka run       # první běh najde hodně inzerátů, Claude ohodnotí top 25
python -m bytovka loop      # pak běží pořád (každých ~10 min)
```

**macOS / Linux – cron** (`crontab -e`):
```
*/10 * * * * cd /cesta/k/bytovka && ./run.sh
```
Na macOS musí mít cron (nebo Terminál) přístup k disku a notebook nesmí spát.
Jednodušší je nechat běžet `python -m bytovka loop` v okně terminálu.

**Windows:** Plánovač úloh → spouštět `.venv\Scripts\python.exe -m bytovka run` každých 10 min,
pracovní složka = složka projektu.

## Jak s tím pracovat v Notionu
- **Stav**: Nový → Zajímá mě → Napsáno → Prohlídka → Beru / Zamítnuto (mění se ručně).
- Doporučený pohled: filtr `Stav = Nový`, řazení `Skóre ↓`.
- V každém inzerátu najdeš důvody skóre, otázky pro pronajímatele a **návrh první zprávy**.
- Když inzerát zlevní, aktualizuje se cena a do *Varování* se zapíše „⬇ Zlevněno z … na …“.

## Nastav si to pro sebe (`config.toml`)
Než to pustíš, uprav hlavně:
- `[search]`: `kinds`, `target_total`, `max_total`, `move_in_by`, `exclude_parts`,
- `[[zones]]`: středy (GPS), poloměry, klíčová slova čtvrtí a PSČ,
- `[llm] profile`: pár vět o sobě a o tom, co hledáš. Podle toho Claude píše shrnutí a varování.

## Ladění (`config.toml`)
| co | kde |
|---|---|
| rozpočet, strop, odhad energií | `[search]` |
| jen samostatný byt, bez spolubydlení | `kinds = ["1+kk", "1+1"]` |
| zóny, poloměry, bonusy | `[[zones]]` |
| vzdálenost k metru | `max_metro_m` |
| kolik inzerátů jde do Clauda | `[llm] max_per_run`, `min_rule_score` |
| okamžitý push na mobil pro top kusy | `[push] provider = "ntfy"` + aplikace ntfy |
| klíčová slova (+/−) | `bytovka/scoring.py` → `KEYWORDS`, `WARNINGS` |

## Jak to funguje a je to bezpečné?
- Každých ~10 minut (± 1 minuta náhodně) stáhne z každého portálu pár stránek výpisu, tedy totéž,
  co prohlížeč při ručním hledání, jen bez obrázků. U nových inzerátů, které projdou filtry, stáhne ještě detail.
  Dohromady jde o desítky požadavků za běh, s pauzou mezi detaily.
- Známé inzeráty si pamatuje v SQLite (`bytovka.sqlite`), takže detail stejného inzerátu nestahuje znovu.
- Fotky nestahuje, nic neposílá zpět na portály a nepřihlašuje se tam.
- Ven jdou jen: dotazy na portály, zápis do *tvého* Notionu a `claude -p` na *tvém* Claude předplatném.
- Riziko blokace: při tomhle objemu nízké. Nejhorší realistický scénář je, že portál dočasně
  vrátí chybu nebo captchu pro tvou IP a ten zdroj chvíli nepůjde. Nesnižuj interval pod 10 minut
  a nepouštěj víc kopií najednou.
- Podmínky portálů automatické stahování obecně nepovolují. Pro osobní hledání bytu to nikdo neřeší,
  ale data dál nepublikuj a nestav nad nimi službu.

## Omezení
- FB skupiny (hlavní zdroj spolubydlení) se stahovat nedají.
- Bazoš nemá GPS, takže zónu určuje podle čtvrti nebo PSČ a vzdálenost k metru u něj chybí.
- Nabídky přes Flatio (na Bezrealitky) mají jednorázový administrativní poplatek. Agent je označí a strhne jim body.
- Notion sám neupozorňuje na nové řádky. Pokud chceš push hned, zapni `[push]`.
- Testy: `pip install pytest && pytest -q` (offline, s falešnými odpověďmi portálů).
