"""Společný model inzerátu – všechny zdroje se převádí sem."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any


@dataclass
class Listing:
    source: str                 # "sreality" | "bezrealitky"
    source_id: str              # ID v rámci zdroje
    url: str
    title: str
    kind: str                   # "1+kk" | "1+1" | "pokoj" | "jiné"
    rent: int | None            # čistý nájem Kč/měs
    charges: int | None = None  # poplatky / zálohy na energie Kč/měs, pokud jsou známé
    deposit: int | None = None  # kauce Kč
    area_m2: float | None = None
    address: str = ""
    lat: float | None = None
    lon: float | None = None
    description: str = ""
    available_from: str | None = None
    agency: bool | None = None  # True = realitka (možná provize), False = přímo majitel
    extra: dict[str, Any] = field(default_factory=dict)

    # doplňuje pipeline
    zone: str | None = None
    metro_station: str | None = None
    metro_dist_m: int | None = None
    total_estimated: int | None = None
    charges_estimated: bool = False
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    llm: dict[str, Any] | None = None

    @property
    def key(self) -> str:
        return f"{self.source}:{self.source_id}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
