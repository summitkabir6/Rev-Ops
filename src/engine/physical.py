"""BOM explosion and cartonization: what is physically in the order and what it bills as."""
import math
from dataclasses import dataclass

from .catalog import Catalog, FailClosed


def explode(catalog: Catalog, listing_id: str, quantity: int = 1) -> dict[str, int]:
    """Listing -> component SKUs and quantities. An unknown listing or component stops the quote."""
    if quantity < 1:
        raise FailClosed(f"quantity must be at least 1, got {quantity}")
    if listing_id not in catalog.bom:
        raise FailClosed(f"no BOM for listing {listing_id!r}")
    components = {sku: n * quantity for sku, n in catalog.bom[listing_id].items()}
    missing = [sku for sku in components if sku not in catalog.skus]
    if missing or not components:
        raise FailClosed(f"BOM for {listing_id} is incomplete: {', '.join(missing) or 'no components'} not in sku_master")
    return components


@dataclass(frozen=True)
class Package:
    sku_id: str
    carton_id: str
    actual_weight_lb: float
    dim_weight_lb: float
    billable_weight_lb: int
    longest_side_in: float
    length_plus_girth_in: float


def cartonize(catalog: Catalog, components: dict[str, int]) -> list[Package]:
    """One carton per unit. Billable weight is the greater of actual and dimensional, rounded up."""
    divisor = catalog.rate_inputs["dim_weight_divisor"]
    packages = []
    for sku_id, n in components.items():
        carton_id = catalog.skus[sku_id].carton
        if carton_id not in catalog.cartons:
            raise FailClosed(f"no carton profile {carton_id!r} for {sku_id}")
        c = catalog.cartons[carton_id]
        sides = sorted((c.length, c.width, c.height), reverse=True)
        dim_weight = c.length * c.width * c.height / divisor
        # Never understate: round the larger of the two weights up to the next whole pound.
        billable = math.ceil(max(c.gross_weight_lb, dim_weight))
        package = Package(sku_id, carton_id, c.gross_weight_lb, round(dim_weight, 2), billable,
                          sides[0], sides[0] + 2 * (sides[1] + sides[2]))
        packages += [package] * n
    return packages
