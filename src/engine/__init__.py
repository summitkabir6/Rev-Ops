"""A runnable reference slice of the order automation engine.

The production engine lives in a private codebase. This package implements its core
calculation path on a synthetic catalog (data/sample/engine/catalog.yml) so the logic
described in docs/order-automation-architecture.md can be read, run and tested:

    listing -> BOM explosion -> cartons and billable weight -> tariff stack
            -> freight rate -> customer price -> audit record

Left out on purpose: Shopify intake, rate shopping across carriers, Freightcom booking
and Klaviyo events, which need live accounts, and the real rate and cost tables.
"""
