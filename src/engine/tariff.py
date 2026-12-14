"""The tariff stack: every duty program that applies to each component, on its correct base.

Most programs charge on the full entered value. Section 232 charges only on the value of
the steel or aluminum in the product. Charging it on the full value is the most expensive
mistake this engine exists to prevent, so it is guarded twice: the rule set is refused at
load if a 232 rule names any other base (catalog.py), and a metal part with no recorded
metal-content value stops the quote here instead of falling back to the full value.
"""
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from .catalog import Catalog, FailClosed

CENT = Decimal("0.01")


def cents(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class DutyLine:
    sku_id: str
    quantity: int
    program: str
    rule_id: str
    duty_base: str
    base_value_usd: Decimal   # per unit
    rate_pct: Decimal
    duty_usd: Decimal         # for the whole quantity


def duty_lines(catalog: Catalog, components: dict[str, int], destination: str, as_of: date) -> list[DutyLine]:
    """Every rule that fired, with the exact base it was charged on. Empty for a duty-free destination."""
    if destination not in catalog.duty_destinations:
        return []
    lines = []
    for sku_id, quantity in components.items():
        sku = catalog.skus[sku_id]
        fired = [r for r in catalog.tariff_rules if r.active_on(as_of) and r.matches(sku)]
        if not any(r.program == "MFN" for r in fired):
            raise FailClosed(f"no active MFN rule covers {sku_id} (HTS {sku.hts}) on {as_of}")
        programs = [r.program for r in fired]
        if len(programs) != len(set(programs)):
            raise FailClosed(f"more than one active rule per program for {sku_id} on {as_of}: {programs}")
        for rule in fired:
            if rule.duty_base == "metal_content_only":
                if sku_id not in catalog.metal_content:
                    raise FailClosed(f"{sku_id} is {sku.metal} but has no Section 232 metal-content value")
                base = catalog.metal_content[sku_id]
            else:
                base = sku.entered_value_usd
            duty = cents(base * quantity * rule.rate_pct / 100)
            lines.append(DutyLine(sku_id, quantity, rule.program, rule.rule_id, rule.duty_base, base, rule.rate_pct, duty))
    return lines
