"""The order engine reference slice. Expected figures are worked by hand from
data/sample/engine/catalog.yml, so a change in either shows up here."""
import copy
from datetime import date
from decimal import Decimal as D

import pytest
import yaml

from src.engine.catalog import DEFAULT_CATALOG, FailClosed, load_catalog, parse_catalog
from src.engine.physical import cartonize, explode
from src.engine.quote import quote
from src.engine.tariff import duty_lines

AS_OF = date(2026, 11, 3)


@pytest.fixture
def raw():
    """The catalog as plain data, for tests that break it on purpose."""
    with open(DEFAULT_CATALOG, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


@pytest.fixture
def catalog():
    return load_catalog()


def duty_by_program(lines):
    totals = {}
    for line in lines:
        totals[line.program] = totals.get(line.program, D(0)) + line.duty_usd
    return totals


# ---------------------------------------------------------------- BOM and cartons

def test_listing_explodes_into_components(catalog):
    assert explode(catalog, "NUO80-PAIR-STAND") == {"NUO80": 2, "NUOSTAND": 1}
    assert explode(catalog, "NUO80-PAIR-STAND", quantity=3) == {"NUO80": 6, "NUOSTAND": 3}


def test_unknown_listing_or_missing_component_fails_closed(catalog, raw):
    with pytest.raises(FailClosed, match="no BOM"):
        explode(catalog, "NUO99-PAIR")
    raw["listing_bom"]["NUO80-PAIR-STAND"]["NUOBENCH"] = 1   # a component nobody added to sku_master
    with pytest.raises(FailClosed, match="NUOBENCH"):
        explode(parse_catalog(raw), "NUO80-PAIR-STAND")


def test_billable_weight_is_the_greater_of_actual_and_dimensional_rounded_up(catalog):
    packages = cartonize(catalog, {"NUO80": 2, "NUOSTAND": 1})
    assert [p.carton_id for p in packages] == ["CTN_NUO80", "CTN_NUO80", "CTN_STAND"]
    dense, bulky = packages[0], packages[2]
    assert (dense.actual_weight_lb, dense.dim_weight_lb, dense.billable_weight_lb) == (84.0, 14.39, 84)   # actual wins
    assert (bulky.actual_weight_lb, bulky.dim_weight_lb, bulky.billable_weight_lb) == (40.0, 41.44, 42)   # dimensional wins
    assert all(p.billable_weight_lb >= max(p.actual_weight_lb, p.dim_weight_lb) for p in packages)


# ---------------------------------------------------------------- tariff stack

def test_tariff_stack_for_a_pair_and_stand_to_the_us(catalog):
    lines = duty_lines(catalog, {"NUO80": 2, "NUOSTAND": 1}, "US", AS_OF)
    assert duty_by_program(lines) == {"MFN": D("13.11"), "S301": D("21.38"), "S232": D("53.00"), "IEEPA": D("57.00")}
    assert sum(l.duty_usd for l in lines) == D("144.49")


def test_section_232_is_charged_on_metal_content_never_on_entered_value(catalog):
    s232 = [l for l in duty_lines(catalog, {"NUO80": 2, "NUOSTAND": 1}, "US", AS_OF) if l.program == "S232"]
    assert {l.sku_id: (l.duty_base, l.base_value_usd) for l in s232} == {
        "NUO80": ("metal_content_only", D("38.00")), "NUOSTAND": ("metal_content_only", D("30.00"))}
    on_metal = sum(l.duty_usd for l in s232)
    on_full_value = (2 * D("120.00") + D("45.00")) * D("50") / 100
    assert (on_metal, on_full_value) == (D("53.00"), D("142.50"))   # the overcharge this guard prevents


def test_a_232_rule_on_the_full_value_is_refused_at_load(raw):
    next(r for r in raw["tariff_rules"] if r["rule_id"] == "S232-50")["duty_base"] = "full_entered_value"
    with pytest.raises(FailClosed, match="Section 232 must use metal_content_only"):
        parse_catalog(raw)


def test_a_metal_part_with_no_232_content_value_fails_closed(raw):
    del raw["material_content_232"]["NUOSTAND"]
    with pytest.raises(FailClosed, match="NUOSTAND is steel but has no Section 232 metal-content value"):
        duty_lines(parse_catalog(raw), {"NUOSTAND": 1}, "US", AS_OF)


def test_a_part_with_no_metal_carries_no_232_duty(catalog):
    lines = duty_lines(catalog, {"NUOMAT": 1}, "US", AS_OF)
    assert sorted(l.program for l in lines) == ["IEEPA", "MFN", "S301"]


def test_rules_apply_by_effective_date_so_old_quotes_replay(catalog):
    then = duty_by_program(duty_lines(catalog, {"NUO80": 1}, "US", date(2025, 4, 1)))
    now = duty_by_program(duty_lines(catalog, {"NUO80": 1}, "US", AS_OF))
    assert (then["S232"], now["S232"]) == (D("9.50"), D("19.00"))   # 25% then, 50% now, both on 38.00
    before_either = duty_by_program(duty_lines(catalog, {"NUO80": 1}, "US", date(2025, 3, 1)))
    assert sorted(before_either) == ["MFN", "S301"]                  # neither program existed yet


def test_expired_or_overlapping_rule_sets_fail_closed(catalog, raw):
    with pytest.raises(FailClosed, match="no active MFN rule"):
        duty_lines(catalog, {"NUO80": 1}, "US", date(2019, 1, 1))
    next(r for r in raw["tariff_rules"] if r["rule_id"] == "S232-25")["effective_to"] = None   # now overlaps S232-50
    with pytest.raises(FailClosed, match="more than one active rule per program"):
        duty_lines(parse_catalog(raw), {"NUO80": 1}, "US", AS_OF)


def test_domestic_destination_carries_no_us_duty(catalog):
    assert duty_lines(catalog, {"NUO80": 2}, "CA", AS_OF) == []


# ---------------------------------------------------------------- freight, price, decision

def test_end_to_end_quote_for_a_pair_and_stand_to_the_us(catalog):
    q = quote(catalog, "NUO80-PAIR-STAND", "US", AS_OF)
    assert q.freight.base == D("199.50")                      # 0.95 x (84 + 84 + 42)
    assert [s[:2] for s in q.freight.surcharges] == [("ADDL-HANDLING-WEIGHT", "CTN_NUO80")] * 2   # only cartons over 50 lb
    assert q.freight.fuel == D("28.93")                        # 14.5% of base, half-up
    assert q.freight.total == D("269.68")
    assert q.duty_total == D("144.49")
    assert q.expected_cost == D("414.17")
    assert q.customer_price == D("447.30")                     # cost + 8% margin buffer
    assert q.decision == "auto_book"


def test_price_never_falls_below_expected_cost(catalog):
    capped = quote(catalog, "NUO80-PAIR-STAND", "US", AS_OF, price_cap=D("420.00"))
    assert capped.customer_price == D("420.00") and capped.margin_buffer == D("5.83")
    with pytest.raises(FailClosed, match="margin floor breached"):
        quote(catalog, "NUO80-PAIR-STAND", "US", AS_OF, price_cap=D("400.00"))


def test_no_lane_means_no_quote(catalog):
    with pytest.raises(FailClosed, match="no carrier lane"):
        quote(catalog, "NUO80-PAIR", "MX", AS_OF)


def test_an_unusually_high_duty_stack_is_held_for_review(raw):
    next(r for r in raw["tariff_rules"] if r["rule_id"] == "S232-50")["rate_pct"] = "200"
    assert quote(parse_catalog(raw), "NUO80-SINGLE", "US", AS_OF).decision == "hold_for_review"


def test_a_quote_replays_identically_from_its_inputs(catalog, raw):
    first = quote(catalog, "NUO80-PAIR-STAND", "US", AS_OF).audit_record()
    again = quote(parse_catalog(copy.deepcopy(raw)), "NUO80-PAIR-STAND", "US", AS_OF).audit_record()
    assert first == again
    assert first["inputs"]["rule_set_version"] == "sample-2026-11"
    assert first["customer_price"] == "447.30" and len(first["input_hash"]) == 64
    other_day = quote(catalog, "NUO80-PAIR-STAND", "US", date(2025, 4, 1)).audit_record()
    assert other_day["input_hash"] != first["input_hash"] and other_day["duty_total"] != first["duty_total"]
