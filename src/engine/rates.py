"""Freight cost from billable weight, lane and surcharges."""
from dataclasses import dataclass
from decimal import Decimal

from .catalog import Catalog, FailClosed
from .physical import Package
from .tariff import cents


@dataclass(frozen=True)
class Freight:
    base: Decimal
    surcharges: list[tuple[str, str, Decimal]]   # (rule id, carton id, amount)
    fuel: Decimal
    residential: Decimal

    @property
    def total(self) -> Decimal:
        return self.base + sum((s[2] for s in self.surcharges), Decimal(0)) + self.fuel + self.residential


def freight(catalog: Catalog, packages: list[Package], destination: str, residential: bool = True) -> Freight:
    if destination not in catalog.lanes:
        raise FailClosed(f"no carrier lane to {destination!r}")
    if not packages:
        raise FailClosed("nothing to ship")
    lane = catalog.lanes[destination]
    base = sum((max(lane["carton_minimum"], cents(lane["rate_per_lb"] * p.billable_weight_lb)) for p in packages),
               Decimal(0))
    surcharges = [(rule["rule_id"], p.carton_id, rule["surcharge"])
                  for p in packages for rule in catalog.shipping_rules
                  if getattr(p, rule["measure"]) > rule["over"]]
    fuel = cents(base * catalog.rate_inputs["fuel_surcharge_pct"] / 100)
    return Freight(base, surcharges, fuel, catalog.rate_inputs["residential_fee"] if residential else Decimal(0))
