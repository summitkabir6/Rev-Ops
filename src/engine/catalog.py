"""Load and validate the catalog and rule set. Money is Decimal from the moment it is read."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import yaml

from src.config import SAMPLE_DIR

DEFAULT_CATALOG = SAMPLE_DIR / "engine" / "catalog.yml"
DUTY_BASES = ("full_entered_value", "metal_content_only")


class FailClosed(Exception):
    """The engine refuses to quote. Raised instead of guessing, with the reason."""


@dataclass(frozen=True)
class Sku:
    sku_id: str
    net_weight_lb: float
    carton: str
    hts: str
    coo: str
    entered_value_usd: Decimal
    metal: str | None


@dataclass(frozen=True)
class Carton:
    carton_id: str
    length: float
    width: float
    height: float
    gross_weight_lb: float


@dataclass(frozen=True)
class TariffRule:
    rule_id: str
    program: str
    rate_pct: Decimal
    duty_base: str
    applies_to: dict
    effective_from: date
    effective_to: date | None

    def active_on(self, day: date) -> bool:
        return self.effective_from <= day and (self.effective_to is None or day <= self.effective_to)

    def matches(self, sku: Sku) -> bool:
        a = self.applies_to
        return (("hts_prefix" not in a or sku.hts.startswith(a["hts_prefix"]))
                and ("coo" not in a or sku.coo == a["coo"])
                and ("metal" not in a or sku.metal in a["metal"]))


@dataclass(frozen=True)
class Catalog:
    rule_set_version: str
    skus: dict[str, Sku]
    bom: dict[str, dict[str, int]]
    metal_content: dict[str, Decimal]
    cartons: dict[str, Carton]
    tariff_rules: list[TariffRule]
    duty_destinations: list[str]
    rate_inputs: dict
    lanes: dict[str, dict]
    shipping_rules: list[dict]


def load_catalog(path: Path | str = DEFAULT_CATALOG) -> Catalog:
    with open(path, encoding="utf-8") as fh:
        return parse_catalog(yaml.safe_load(fh))


def parse_catalog(raw: dict) -> Catalog:
    rules = [TariffRule(r["rule_id"], r["program"], Decimal(str(r["rate_pct"])), r["duty_base"],
                        r["applies_to"], r["effective_from"], r["effective_to"])
             for r in raw["tariff_rules"]]
    for rule in rules:
        if rule.duty_base not in DUTY_BASES:
            raise FailClosed(f"tariff rule {rule.rule_id}: unknown duty base {rule.duty_base!r}")
        # Section 232 is charged on the metal in the product, never on the whole entered value.
        # A rule set that says otherwise is refused outright rather than applied.
        if rule.program == "S232" and rule.duty_base != "metal_content_only":
            raise FailClosed(f"tariff rule {rule.rule_id}: Section 232 must use metal_content_only as its duty base")
    money = {k: Decimal(str(v)) for k, v in raw["rate_calc_inputs"].items() if k != "dim_weight_divisor"}
    return Catalog(
        rule_set_version=raw["rule_set_version"],
        skus={sid: Sku(sid, s["net_weight_lb"], s["carton"], s["hts"], s["coo"],
                       Decimal(str(s["entered_value_usd"])), s["metal"])
              for sid, s in raw["sku_master"].items()},
        bom=raw["listing_bom"],
        metal_content={sid: Decimal(str(m["content_value_usd"])) for sid, m in raw["material_content_232"].items()},
        cartons={cid: Carton(cid, c["length"], c["width"], c["height"], c["gross_weight_lb"])
                 for cid, c in raw["carton_profiles"].items()},
        tariff_rules=rules,
        duty_destinations=raw["duty_destinations"],
        rate_inputs={"dim_weight_divisor": raw["rate_calc_inputs"]["dim_weight_divisor"], **money},
        lanes={k: {f: Decimal(str(v)) for f, v in lane.items()} for k, lane in raw["lanes"].items()},
        shipping_rules=[{**r, "surcharge": Decimal(str(r["surcharge"]))} for r in raw["shipping_rules"]],
    )
