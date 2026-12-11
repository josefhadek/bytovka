"""Offline testy: falešné odpovědi portálů, falešný Notion, falešný `claude`."""
import pytest
import json

import stat
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bytovka import llm, pipeline, scoring  # noqa: E402
from bytovka.models import Listing  # noqa: E402
from bytovka.notion import Notion  # noqa: E402



def cfg(tmp_path, **llm_over):
    c = tomllib.loads((ROOT / "config.example.toml").read_text(encoding="utf-8"))
    c["run"]["db_path"] = str(tmp_path / "t.sqlite")
    c["llm"].update(llm_over)
    return c


# ---------- falešné HTTP ----------
def _sr(id_, sub, subname, name, price, district, part, street, lat, lon, premise=None):
    return {"id": id_, "name": name, "categorySubCb": {"name": subname, "value": sub}, "priceCzk": price,
            "premiseId": premise,
            "locality": {"citySeoName": "praha", "cityPartSeoName": part.lower(), "streetSeoName": "ulice",
                         "district": district, "cityPart": part, "street": street, "latitude": lat, "longitude": lon}}


SREALITY_RESULTS = [
    # Dejvice, u metra, levné → má projít s vysokým skóre
    _sr(111, 2, "1+kk", "Pronájem bytu 1+kk 34 m²", 17500, "Praha 6", "Dejvice", "Jugoslávských partyzánů",
        50.1010, 14.3945, premise=1),
    # Chodov → mimo zóny
    _sr(222, 3, "1+1", "Pronájem bytu 1+1 40 m²", 16000, "Praha 4", "Chodov", "Roztylská", 50.031, 14.491),
    # Karlín, drahé → vyřadit
    _sr(333, 2, "1+kk", "Pronájem bytu 1+kk 30 m²", 27000, "Praha 8", "Karlín", "Thámova", 50.0925, 14.4500),
]


def sreality_html(results):
    nd = {"props": {"pageProps": {"dehydratedState": {"queries": [
        {"queryKey": ["timestamp"], "state": {"data": 1}},
        {"queryKey": ["estatesSearch", {"page": 1}], "state": {"data": {
            "pagination": {"limit": 22, "offset": 0, "total": len(results)}, "results": results}}}]}}}}
    return '<html><script id="__NEXT_DATA__" type="application/json">' + json.dumps(nd) + "</script></html>"


SREALITY_DETAIL_HTML = sreality_html([]).replace('"queries"', '"detail": {"text": {"value": "Krásný plně vybavený byt, pračka, myčka. Bez provize. Kauce 2 nájmy."}, "params": [{"name": "Poplatky za energie", "value": "2 500 Kč"}, {"name": "Kauce", "value": "35 000 Kč"}, {"name": "Datum nastěhování", "value": "01.01.2027"}]}, "queries"')

BEZREALITKY_OK = {"data": {"listAdverts": {"totalCount": 2, "list": [
    {   # Holešovice, přímo majitel → projít
        "id": "900001", "uri": "900001-nabidka-pronajem-bytu-dukelskych-hrdinu-praha", "disposition": "DISP_1_1",
        "surface": 38, "price": 18000, "charges": 3500, "currency": "CZK", "availableFrom": 1798761600,
        "address": "Dukelských hrdinů, Praha 7 - Holešovice", "gps": {"lat": 50.1003, "lng": 14.4335},
        "description": "Byt po rekonstrukci, balkon, klidné místo."},
    {   # stejný byt jako Sreality 111 (duplicitní) – jen jiná čísla o kousek
        "id": "900002", "uri": "900002-x", "disposition": "DISP_1_KK", "surface": 33, "price": 17500,
        "charges": 2500, "currency": "CZK", "address": "Jugoslávských partyzánů, Praha 6 - Dejvice",
        "gps": {"lat": 50.10102, "lng": 14.39455}, "description": "Pouze krátkodobě, airbnb."},
]}}}


class Resp:
    def __init__(self, data, code=200):
        self._d, self.status_code, self.text = data, code, json.dumps(data)

    def json(self):
        return self._d

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class HtmlResp(Resp):
    def __init__(self, text, code=200):
        super().__init__({}, code)
        self.text = text


class FakeSession:
    def __init__(self):
        self.gql_calls = 0

    def get(self, url, params=None, headers=None, timeout=None):
        if url.startswith("https://www.sreality.cz/hledani/"):
            if (params or {}).get("strana"):
                return HtmlResp(sreality_html([]))
            kind = (params or {}).get("velikost")
            return HtmlResp(sreality_html([r for r in SREALITY_RESULTS if r["categorySubCb"]["name"] == kind]))
        return HtmlResp(SREALITY_DETAIL_HTML)

    def post(self, url, json=None, headers=None, timeout=None):
        self.gql_calls += 1
        # první dotaz: API „nezná“ pole deposit → kód ho má vyhodit a zkusit znovu
        if "deposit" in json["query"]:
            return Resp({"errors": [{"message": 'Cannot query field "deposit" on type "Advert".'}]})
        return Resp(BEZREALITKY_OK)


class FakeNotion:
    def __init__(self):
        self.created, self.updated = [], []

    def create(self, l):
        # ověř, že se payload pro Notion dá sestavit
        n = Notion.__new__(Notion)
        n.signature = "*— Test Claude*"
        n.properties(l), n.children(l)
        self.created.append(l)
        return f"page-{l.source_id}"

    def update_price(self, page_id, l, old):
        self.updated.append((page_id, old, l.total_estimated))


def test_end_to_end(tmp_path, monkeypatch):
    c = cfg(tmp_path, enabled=False)
    c["search"]["kinds"] = ["1+kk", "1+1"]
    for name in ("bazos", "expats", "ulovdomov"):
        c["sources"][name]["enabled"] = False
    fake = FakeSession()
    monkeypatch.setattr(pipeline, "make_session", lambda **kw: fake)
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: None)
    notion = FakeNotion()

    stats = pipeline.run_once(c, notion=notion)
    keys = {l.key for l in notion.created}
    assert "sreality:111" in keys
    assert "bezrealitky:900001" in keys
    assert "sreality:222" not in keys          # mimo zóny
    assert "sreality:333" not in keys          # drahé
    assert "bezrealitky:900002" not in keys    # duplicita k sreality:111
    assert stats["duplicate"] == 1
    assert fake.gql_calls == 2                 # samoopravný retry

    dej = next(l for l in notion.created if l.key == "sreality:111")
    assert dej.zone == "Dejvice / P6" and dej.metro_station == "Dejvická"
    assert dej.charges == 2500 and dej.total_estimated == 20000 and not dej.charges_estimated
    assert dej.deposit == 35000
    hol = next(l for l in notion.created if l.key == "bezrealitky:900001")
    assert hol.zone == "Holešovice" and hol.total_estimated == 21500
    assert hol.available_from == "2027-01-01"

    # druhý běh: nic nového, jen zlevnění
    SREALITY_RESULTS[0]["priceCzk"] = 16500
    stats2 = pipeline.run_once(c, notion=notion)
    assert stats2["new"] == 0 and stats2["price_drop"] == 1
    assert notion.updated == [("page-111", 20000, 19000)]


def test_scoring_flags(tmp_path):
    c = cfg(tmp_path)
    l = Listing(source="sreality", source_id="1", url="u", title="Pronájem bytu 1+kk 20 m²", kind="1+kk",
                rent=7000, area_m2=20, lat=50.0755, lon=14.4380, address="Praha 2 - Vinohrady",
                description="Pouze krátkodobě. Nelze trvalé bydliště. Provize 1 nájem.", agency=True,
                available_from="01.03.2027")
    scoring.apply_location(l, c)
    scoring.apply_price(l, c)
    assert scoring.hard_reject(l, c) is None
    scoring.rule_score(l, c)
    text = " | ".join(l.reasons)
    assert "podezřele levné" in text and "krátkodobě" in text and "trvalé" in text
    assert "provizi" in text and "volné až od 2027-03-01" in text
    assert l.score < 50


def test_bez_provize_is_not_warning(tmp_path):
    c = cfg(tmp_path)
    l = Listing(source="bezrealitky", source_id="2", url="u", title="t", kind="1+1", rent=15000, charges=3000,
                lat=50.093, lon=14.453, description="Bez provize, pračka.", agency=False)
    scoring.apply_location(l, c); scoring.apply_price(l, c); scoring.rule_score(l, c)
    assert "bez provize" in l.reasons and not any("provizi" in r for r in l.reasons)


def test_address_fallback_without_gps(tmp_path):
    c = cfg(tmp_path)
    l = Listing(source="sreality", source_id="3", url="u", title="t", kind="1+kk", rent=15000,
                address="Praha 8 - Karlín, Pernerova")
    scoring.apply_location(l, c)
    assert l.zone == "Karlín" and l.metro_station is None


def test_claude_cli_backend(tmp_path, monkeypatch):
    """Falešný `claude` vrací stejný obal jako `claude -p --output-format json`."""
    fake = tmp_path / "claude"
    inner = {"score_adjust": 40, "summary": "Dobrý byt.", "red_flags": [], "questions": ["Kdy prohlídka?"],
             "draft_message": "Dobrý den, mám zájem."}
    fake.write_text("#!/usr/bin/env python3\nimport json,sys\nsys.stdin.read()\n"
                    f"print(json.dumps({{'type':'result','is_error':False,'result':'```json\\n'+json.dumps({inner!r})+'\\n```'}}))\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    c = cfg(tmp_path, backend="claude_cli", claude_bin=str(fake))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "should-be-stripped")
    l = Listing(source="sreality", source_id="9", url="u", title="t", kind="1+kk", rent=18000)
    res = llm.assess(l, c)
    assert res["summary"] == "Dobrý byt." and res["score_adjust"] == 25  # oříznuto na max


def test_notion_payload_signature():
    n = Notion.__new__(Notion)
    n.signature = "*— Test Claude*"
    l = Listing(source="sreality", source_id="1", url="https://x", title="T", kind="1+kk", rent=18000,
                llm={"summary": "s", "red_flags": ["x"], "questions": [], "draft_message": "Dobrý den."})
    blocks = n.children(l)
    quote = next(b for b in blocks if b["type"] == "quote")["quote"]["rich_text"]
    assert quote[-1]["text"]["content"] == "— Test Claude" and quote[-1]["annotations"]["italic"]
    props = n.properties(l)
    assert props["Varování"]["rich_text"][0]["text"]["content"] == "⚠ x"


# ---------- nové zdroje (HTML podle předpokládané struktury) ----------
from bytovka.sources import bazos, bezrealitky, expats, sreality, ulovdomov  # noqa: E402

BAZOS_HTML = """<html><body>
<div class="inzeraty inzeratyflex">
  <div class="inzeratynadpis"><a href="/inzerat/187654321/pronajem-bytu-1kk-dejvice.php"><img src="x.jpg"></a>
    <h2 class="nadpis"><a href="/inzerat/187654321/pronajem-bytu-1kk-dejvice.php">Pronájem bytu 1+kk 28 m2, Dejvice</a></h2>
    <span class="velikost10"> - [30.11. 2026]</span>
    <div class="popis">Pronajmu útulný byt u metra Dejvická, cena včetně energií. Volné od 1.1.2027.</div></div>
  <div class="inzeratycena"><b><span>19 500 Kč</span></b></div>
  <div class="inzeratylok">Praha 6<br>160 00</div>
</div>
<div class="inzeraty inzeratyflex">
  <div class="inzeratynadpis">
    <h2 class="nadpis"><a href="https://reality.bazos.cz/inzerat/187650000/pokoj.php">Pronájem pokoje ve spolubydlení</a></h2>
    <div class="popis">Volný pokoj v bytě 3+1, Karlín, 9 000 Kč + energie.</div></div>
  <div class="inzeratycena"><b>9 000 Kč</b></div>
  <div class="inzeratylok">Praha 8<br>186 00</div>
</div>
<div class="inzeraty inzeratyflex">
  <h2 class="nadpis"><a href="/inzerat/187600000/byt-2kk.php">Pronájem bytu 2+kk Chodov</a></h2>
  <div class="inzeratycena"><b>21 000 Kč</b></div><div class="inzeratylok">Praha 4<br>149 00</div>
</div></body></html>"""

EXPATS_HTML = """<html><body><div class="list">
<article class="item"><a href="/praguerealestate/for-rent/apartments/328116-room-flatshare-in-prague">
  <h3>Apartment for rent, Flatshare, 10m2</h3></a>
  <p>Za Pohořelcem, Praha 6 - Střešovice</p><p>13 000 CZK / month, excluding utility fees</p><p>No commission!</p></article>
<article class="item"><a href="/praguerealestate/for-rent/apartments/330001-1-kk-apartment-in-prague">
  <h3>Apartment for rent, 1+kk, 31m2</h3></a>
  <p>Dukelských hrdinů, Praha 7 - Holešovice</p><p>21 500 CZK / month, including utility fees</p></article>
</div></body></html>"""


def test_bazos_parse_and_zone(tmp_path):
    c = cfg(tmp_path)
    items = {l.source_id: l for l in bazos.parse_list(BAZOS_HTML)}
    assert set(items) == {"187654321", "187650000", "187600000"}
    a = items["187654321"]
    assert a.kind == "1+kk" and a.rent == 19500 and a.charges == 0 and a.area_m2 == 28
    assert a.url == "https://reality.bazos.cz/inzerat/187654321/pronajem-bytu-1kk-dejvice.php"
    scoring.apply_location(a, c)
    assert a.zone == "Dejvice / P6"          # podle klíčového slova/PSČ, bez GPS
    room = items["187650000"]
    scoring.apply_location(room, c)
    assert room.kind == "pokoj" and room.rent == 9000 and room.zone == "Karlín"
    chodov = items["187600000"]
    scoring.apply_location(chodov, c)
    assert chodov.zone is None


def test_expats_parse(tmp_path):
    c = cfg(tmp_path)
    items = {l.source_id: l for l in expats.parse_list(EXPATS_HTML)}
    room, flat = items["328116"], items["330001"]
    assert room.kind == "pokoj" and room.rent == 13000 and room.charges is None and room.agency is False
    assert "Střešovice" in room.address
    assert flat.kind == "1+kk" and flat.rent == 21500 and flat.charges == 0 and flat.area_m2 == 31
    for l in (room, flat):
        scoring.apply_location(l, c)
    assert room.zone == "Dejvice / P6" and flat.zone == "Holešovice"


def test_ulovdomov_generic_json():
    data = {"props": {"pageProps": {"offers": [
        {"id": 555, "disposition": "onePlusKk", "rentalPrice": {"value": 18900}, "monthlyFee": {"value": 2500},
         "area": 30, "street": "Thákurova", "villagePart": "Dejvice", "gps": {"lat": 50.104, "lng": 14.391},
         "seo": "pronajem/bytu/1-kk/praha-dejvice/555", "description": "Pěkný byt."},
        {"id": 1, "price": 5_000_000, "lat": 50.1, "lng": 14.4},          # prodej → mimo rozsah ceny
        {"id": 2, "title": "banner", "price": 200},                           # není inzerát
    ]}}}
    html = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(data) + "</script>"
    items = ulovdomov.parse_html(html, "https://www.ulovdomov.cz/pronajem/bytu/praha")
    assert len(items) == 1
    l = items[0]
    assert l.rent == 18900 and l.charges == 2500 and l.lat == 50.104 and "Dejvice" in l.address
    assert l.url == "https://www.ulovdomov.cz/pronajem/bytu/1-kk/praha-dejvice/555"


def test_flatio_fee_and_included_energy(tmp_path):
    c = cfg(tmp_path)
    l = Listing(source="bezrealitky", source_id="7", url="u", title="t", kind="pokoj", rent=15561, charges=2746,
                lat=50.075, lon=14.432, address="Lublaňská, Praha - Vinohrady",
                description="Pronájem přes Flatio. Administrativní poplatek 11 636 Kč.", agency=False)
    scoring.apply_location(l, c); scoring.apply_price(l, c); scoring.rule_score(l, c)
    assert l.extra["one_time_fee"] == 11636
    assert any("Flatio" in r for r in l.reasons)
    l2 = Listing(source="sreality", source_id="8", url="u", title="t", kind="1+kk", rent=20000,
                 description="Cena je včetně energií a internetu.")
    scoring.apply_price(l2, c)
    assert l2.charges == 0 and l2.total_estimated == 20000 and not l2.charges_estimated


def test_bezrealitky_shared_rooms():
    a = {"id": "1", "uri": "1-x", "disposition": "DISP_5_KK", "price": 15561, "description": "Určeno ke spolubydlení."}
    b = {"id": "2", "uri": "2-x", "disposition": "DISP_4_KK", "price": 24000, "description": "Celý byt pro rodinu."}
    assert bezrealitky._is_shared(a) and not bezrealitky._is_shared(b)


def test_expats_real_slug_and_title():
    html = """<div><a href="/praguerealestate/for-rent/apartments/304111-1-plus-kk-studio-in-prague">
      <h3>Apartment for rent, 1+KK - Studio, 38m2</h3></a><p>Parléřova, Praha 6 - Střešovice</p>
      <p>25 000 CZK / month</p></div>
      <div><a href="/praguerealestate/for-rent/apartments/333833-2-plus-1-1-bedroom-in-prague">
      <h3>Apartment for rent, 2+1 - 1 bedroom, 45m2</h3></a><p>Šestidomí, Praha 6 - Bubeneč</p>
      <p>20 000 CZK / month, excluding utility fees, excluding agency fees</p></div>"""
    items = {l.source_id: l for l in expats.parse_list(html)}
    assert items["304111"].kind == "1+kk" and items["304111"].rent == 25000 and items["304111"].area_m2 == 38
    assert items["333833"].kind == "2+1"
    assert "Bubeneč" in items["333833"].address


def test_bezrealitky_unknown_argument_retry():
    class S:
        def __init__(self):
            self.queries = []

        def post(self, url, json=None, headers=None, timeout=None):
            self.queries.append(json["query"])
            if "description(locale: CS)" in json["query"]:
                return Resp({"errors": [{"message": 'Unknown argument "locale" on field "description" of type "Advert".'}]})
            return Resp({"data": {"listAdverts": {"list": []}}})
    s = S()
    bezrealitky._post(s, ["id", "description(locale: CS)", "address(locale: CS)"], {"limit": 1})
    assert len(s.queries) == 2
    assert "      description\n" in s.queries[1] and "address(locale: CS)" in s.queries[1]


def test_sreality_real_page_2026_11_30():
    """Skutečná stránka https://www.sreality.cz/hledani/pronajem/byty/praha stažená 30. 11. 2026."""
    f = ROOT / "tests/fixtures/sreality_search_2026-11-30.html"
    if not f.exists():
        pytest.skip("lokální fixture se skutečnou stránkou (v .gitignore)")
    html = f.read_text(encoding="utf-8")
    results, pag = sreality.results_from_html(html)
    assert len(results) == 20 and pag["total"] == 3768
    items = [sreality.parse_result(e) for e in results]
    by_id = {l.source_id: l for l in items}
    l = by_id["190193740"]
    assert l.kind == "1+kk" and l.rent == 28000 and l.area_m2 == 36 and l.agency is True
    assert l.url == "https://www.sreality.cz/detail/pronajem/byt/1+kk/praha-horni-mecholupy-u-hostivarskeho-nadrazi/190193740"
    assert l.lat and l.lon and "Praha 10" in l.address
    assert by_id["71503948"].kind == "jiné" and by_id["71503948"].rent == 90678


def test_ulovdomov_api_search(tmp_path):
    c = cfg(tmp_path)
    resp = {"success": True, "data": {"offers": [
        {"id": 4711, "title": "Pronájem bytu 1+kk 23 m2", "disposition": "onePlusKk",
         "rentalPrice": {"value": 18000, "currency": "CZK"}, "monthlyFeesPrice": {"value": 2000},
         "area": 23, "street": {"id": 1, "title": "Thákurova"}, "villagePart": {"id": 2, "title": "Dejvice"},
         "village": {"id": 3, "title": "Praha"}, "geoCoordinates": {"lat": 50.1035, "lng": 14.3905},
         "absoluteUrl": "https://www.ulovdomov.cz/inzerat/pronajem-bytu-1-kk-23-m2/4711"}]}}
    sent = []

    class S:
        def post(self, url, params=None, json=None, headers=None, timeout=None):
            sent.append((url, params, json))
            return Resp(resp if json["parameters"][0]["value"] == "rent" else {"data": {"offers": []}})
    items = ulovdomov.search(c, S())
    assert len(items) == 1
    l = items[0]
    assert (l.kind, l.rent, l.charges, l.area_m2) == ("1+kk", 18000, 2000, 23.0)
    assert l.address == "Thákurova, Dejvice, Praha" and l.lat == 50.1035
    assert l.url.endswith("/4711")
    url, params, body = sent[0]
    assert url == "https://ud.api.ulovdomov.cz/v2/offer/find" and params["sorting"] == "latest"
    b = body["bounds"]
    assert b["southWest"]["lat"] < 50.076 < b["northEast"]["lat"] and b["southWest"]["lng"] < 14.385
    assert {"name": "propertyType", "value": "flat"} in body["parameters"]


def test_sreality_real_detail_2026_11_30():
    """Skutečný detail 1+kk Slezská (Vinohrady) stažený 30. 11. 2026 (lokální fixture, není v gitu)."""
    f = ROOT / "tests/fixtures/sreality_detail_2026-11-30.html"
    if not f.exists():
        pytest.skip("lokální fixture se skutečnou stránkou (v .gitignore)")
    html = f.read_text(encoding="utf-8")
    l = Listing(source="sreality", source_id="1469972556", url="u", title="Pronájem bytu 1+kk 25 m²", kind="1+kk",
                rent=18000)
    sreality._scan_detail(sreality._next_data(html), l)
    assert l.charges == 2000 and l.available_from == "2026-12-14"
    assert l.extra["inserted"] == "2026-10-26" and l.extra["edited"] == "2026-11-30"
    assert l.description.startswith("Poznámka k ceně: Poplatky za společné domovní služby")
    assert "zrekonstruované zařízené studio" in l.description
    assert l.extra.get("commission") is None or l.extra["commission"] == 0


def test_ulovdomov_address_dedupe():
    blob = {"offers": [{"id": 1, "rentalPrice": 18000, "street": "Hartigova", "villagePart": "Žižkov",
                        "village": "Praha", "address": {"a": "praha", "b": "zizkov", "c": "hartigova"},
                        "geoCoordinates": {"lat": 50.0886, "lng": 14.4599}}]}
    l = ulovdomov.parse_json_blob(blob, "https://www.ulovdomov.cz")[0]
    assert l.address == "Hartigova, Žižkov, Praha"


def test_retry_sessions():
    from bytovka.sources._common import make_session
    read = make_session().get_adapter("https://x").max_retries
    write = make_session(safe_to_repeat=False).get_adapter("https://x").max_retries
    assert read.connect == 4 and read.read == 3
    assert write.connect == 4 and write.read == 0 and 500 not in write.status_forcelist


def test_zone_keyword_outside_circle(tmp_path):
    c = cfg(tmp_path)
    # východní Holešovice (Dělnická) leží mimo kruh, ale adresa je jasná
    l = Listing(source="bezrealitky", source_id="839643", url="u", title="t", kind="1+1", rent=19000,
                lat=50.1040, lon=14.4560, address="Dělnická, Praha - Holešovice")
    scoring.apply_location(l, c)
    assert l.zone == "Holešovice"
    z = Listing(source="sreality", source_id="1", url="u", title="t", kind="1+kk", rent=18000, charges=0,
                lat=50.0870, lon=14.4560, address="Cimburkova, Praha 3 - Žižkov")
    scoring.apply_location(z, c); scoring.apply_price(z, c)
    assert scoring.hard_reject(z, c) in ("mimo zóny", "vyloučená čtvrť (Žižkov)")


def test_two_room_kinds():
    from bytovka.sources._common import kind_in
    assert kind_in("Pronájem bytu 2+kk 45 m²") == "2+kk"
    assert kind_in("Pronájem bytu 2+1 60 m²") == "2+1"
    assert kind_in("Pronájem bytu 1+kk 25 m²") == "1+kk"
    assert kind_in("byt 12+1") != "2+1"
    assert sreality.parse_result(_sr(9, 4, "2+kk", "Pronájem bytu 2+kk 44 m²", 23000, "Praha 6", "Dejvice",
                                     "Bučkova", 50.10, 14.39)).kind == "2+kk"
    assert bezrealitky.parse_item({"id": "5", "uri": "5-x", "disposition": "DISP_2_KK", "price": 22000}).kind == "2+kk"


def test_duplicates_same_source_kind_and_no_gps():
    from bytovka.store import same_flat
    from bytovka.models import Listing
    # stejný byt na Sreality dvakrát (1+1 a 2+kk), jiné ID
    a = Listing("sreality", "1", "u", "t", "1+1", 19990, area_m2=45, lat=50.0790, lon=14.4560,
                address="Boleslavská, Praha 3 - Vinohrady")
    b = Listing("sreality", "2", "u", "t", "2+kk", 19990, area_m2=45, lat=50.0791, lon=14.4561,
                address="Boleslavská, Praha 3 - Vinohrady")
    assert same_flat(a, b)
    # Bazoš bez GPS, ulice jen v nadpisu × UlovDomov s GPS
    c = Listing("bazos", "3", "u", "2+kk, 55m2, Praha 6 - Vokovice, ul. Africká u metra Veleslavín", "2+kk",
                18500, area_m2=55, address="Praha 6, 160 00")
    d = Listing("ulovdomov", "4", "u", "t", "2+kk", 18500, area_m2=55, lat=50.096, lon=14.346,
                address="Africká, Vokovice, Praha")
    assert same_flat(c, d) and same_flat(d, c.to_dict())
    # jiný portál počítá nájem jinak, ale celkem sedí
    e = Listing("sreality", "5", "u", "t", "1+kk", 17000, area_m2=28, lat=50.0960, lon=14.4630)
    f = Listing("ulovdomov", "6", "u", "t", "1+kk", 20000, area_m2=28, lat=50.0965, lon=14.4635)
    e.total_estimated, f.total_estimated = 20000, 20000
    assert same_flat(e, f)
    # sousední byt v domě: jiná plocha → není duplicita
    g = Listing("sreality", "7", "u", "t", "1+kk", 17000, area_m2=40, lat=50.0960, lon=14.4630)
    g.total_estimated = 20000
    assert not same_flat(e, g)


def test_old_sreality_listing_rejected(tmp_path):
    from datetime import date, timedelta
    from bytovka import scoring
    from bytovka.models import Listing
    c = cfg(tmp_path)
    l = Listing("sreality", "9", "u", "t", "1+kk", 17000, lat=50.1003, lon=14.3936,
                address="Verdunská, Praha 6 - Bubeneč")
    scoring.apply_location(l, c); scoring.apply_price(l, c)
    l.extra["inserted"] = (date.today() - timedelta(days=40)).isoformat()
    assert scoring.hard_reject(l, c).startswith("starý inzerát")
    l.extra["inserted"] = (date.today() - timedelta(days=3)).isoformat()
    assert scoring.hard_reject(l, c) is None


def test_notion_page_id_from_url():
    from bytovka.notion import page_id_from
    want = "0123456789abcdef0123456789abcdef"
    assert page_id_from("https://www.notion.so/Pronajem-Praha-0123456789abcdef0123456789abcdef") == want
    assert page_id_from("01234567-89ab-cdef-0123-456789abcdef") == want
    assert page_id_from("https://www.notion.so/ws/X-0123456789abcdef0123456789abcdef?pvs=4") == want
