"""Quote and decision: combine the engines into one customer price and one audit record.

    python -m src.engine.quote --listing NUO80-PAIR-STAND --dest US
    python -m src.engine.quote --listing NUO80-PAIR-STAND --dest US --as-of 2025-04-01
    python -m src.engine.quote --listing NUO80-PAIR --dest CA --json

A quote is a pure function of (catalog, listing, quantity, destination, date). The audit
record carries those inputs, a hash of them, the rule set version and every line of the
calculation, so any quote can be replayed later and compared with a carrier invoice.
The engine either returns a complete quote or refuses with a reason. It never returns a
partial or estimated one.
"""
import argparse
import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal

from .catalog import Catalog, FailClosed, load_catalog
from .physical import Package, cartonize, explode
from .rates import Freight, freight
from .tariff import DutyLine, cents, duty_lines


@dataclass(frozen=True)
class Quote:
    listing_id: str
    quantity: int
    destination: str
    as_of: date
    rule_set_version: str
    components: dict[str, int]
    packages: list[Package]
    duties: list[DutyLine]
    freight: Freight
    duty_total: Decimal
    expected_cost: Decimal     # what the order costs to ship: freight + duty
    margin_buffer: Decimal
    customer_price: Decimal
    decision: str              # auto_book | hold_for_review

    def audit_record(self) -> dict:
        inputs = {"listing_id": self.listing_id, "quantity": self.quantity, "destination": self.destination,
                  "as_of": self.as_of.isoformat(), "rule_set_version": self.rule_set_version}
        record = {
            "inputs": inputs,
            "input_hash": hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest(),
            "components": self.components,
            "packages": [asdict(p) for p in self.packages],
            "duties": [asdict(d) for d in self.duties],
            "freight": {"base": self.freight.base, "fuel": self.freight.fuel, "residential": self.freight.residential,
                        "surcharges": [{"rule_id": r, "carton_id": c, "amount": a} for r, c, a in self.freight.surcharges],
                        "total": self.freight.total},
            "duty_total": self.duty_total,
            "expected_cost": self.expected_cost,
            "margin_buffer": self.margin_buffer,
            "customer_price": self.customer_price,
            "decision": self.decision,
        }
        return json.loads(json.dumps(record, default=str))   # plain JSON types: Decimal -> "12.34"


def quote(catalog: Catalog, listing_id: str, destination: str, as_of: date, quantity: int = 1,
          price_cap: Decimal | None = None) -> Quote:
    """Raises FailClosed if any input the price depends on is missing or inconsistent.

    price_cap is a promotional ceiling on what the customer is charged. If it would push
    the price below the expected cost, the quote is refused rather than booked at a loss.
    """
    components = explode(catalog, listing_id, quantity)
    packages = cartonize(catalog, components)
    duties = duty_lines(catalog, components, destination, as_of)
    cost = freight(catalog, packages, destination)
    duty_total = sum((d.duty_usd for d in duties), Decimal(0))
    expected_cost = cost.total + duty_total
    margin = cents(expected_cost * catalog.rate_inputs["margin_buffer_pct"] / 100)
    price = expected_cost + margin
    if price_cap is not None and price_cap < price:
        price, margin = price_cap, price_cap - expected_cost
    if price < expected_cost:
        raise FailClosed(f"margin floor breached: price {price} is below expected cost {expected_cost}")
    # A stacked duty rate this high is legitimate but rare enough that a person should look.
    stacked = max((sum(d.rate_pct for d in duties if d.sku_id == sku) for sku in components), default=Decimal(0))
    decision = "hold_for_review" if stacked >= 200 else "auto_book"
    return Quote(listing_id, quantity, destination, as_of, catalog.rule_set_version, components, packages,
                 duties, cost, duty_total, expected_cost, margin, price, decision)


def render(q: Quote) -> str:
    lines = [f"Quote: {q.quantity} x {q.listing_id} to {q.destination}, rules as of {q.as_of} ({q.rule_set_version})", "",
             "Components: " + ", ".join(f"{n} x {sku}" for sku, n in q.components.items()), "", "Packages:"]
    lines += [f"  {p.carton_id:<10} actual {p.actual_weight_lb:>6.1f} lb   dimensional {p.dim_weight_lb:>6.2f} lb   "
              f"billable {p.billable_weight_lb:>3} lb" for p in q.packages]
    lines += ["", "Duty:"]
    if not q.duties:
        lines.append(f"  none: {q.destination} is not a duty destination")
    lines += [f"  {d.sku_id:<9} {d.program:<6} {d.rate_pct:>5}% of {d.duty_base:<19} "
              f"{d.quantity} x {d.base_value_usd:>7} = {d.duty_usd:>8}" for d in q.duties]
    f = q.freight
    lines += ["", "Freight:", f"  base lane rate {f.base:>29}"]
    lines += [f"  {rule} ({carton}) {amount:>{43 - len(rule) - len(carton) - 3}}" for rule, carton, amount in f.surcharges]
    lines += [f"  fuel surcharge {f.fuel:>29}", f"  residential delivery {f.residential:>23}", "",
              f"Freight total        {f.total:>25}",
              f"Duty total           {q.duty_total:>25}",
              f"Expected cost        {q.expected_cost:>25}",
              f"Margin buffer        {q.margin_buffer:>25}",
              f"Customer price       {q.customer_price:>25}",
              "", f"Decision: {q.decision}",
              f"Audit input hash: {q.audit_record()['input_hash'][:16]}"]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--listing", required=True)
    parser.add_argument("--dest", required=True, help="destination country, e.g. US or CA")
    parser.add_argument("--qty", type=int, default=1)
    parser.add_argument("--as-of", type=date.fromisoformat, default=date(2026, 11, 3),
                        help="date the tariff rules are evaluated on (default 2026-11-03, so output is reproducible)")
    parser.add_argument("--json", action="store_true", help="print the audit record instead of the summary")
    args = parser.parse_args()
    try:
        q = quote(load_catalog(), args.listing, args.dest, args.as_of, args.qty)
    except FailClosed as exc:
        raise SystemExit(f"FAIL CLOSED, no quote issued: {exc}")
    print(json.dumps(q.audit_record(), indent=2) if args.json else render(q))


if __name__ == "__main__":
    main()
