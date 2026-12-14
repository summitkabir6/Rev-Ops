"""Checks that explain a variance.

Every check answers two questions from one shared filter:
    totals   records   how many records show this cause
             effect    how much those records move (other source - source of truth), in the
                       metric's own units, or NULL when the effect cannot be added up (rates).
    rows     the records themselves, each with its own effect, so a total can be traced to
             the orders or people behind it. Because both come from the same FROM/WHERE,
             the rows always add up to the total.

The checks for one metric are written to split the variance into parts that do not
overlap, so for counts and money their effects add up to the whole variance. The
report prints how much the checks explain; whatever is left is unexplained and says so.
The most likely cause is the check with the largest effect.

Rows are identified by order name, customer key or PostHog person id. Never by email.
"""
from dataclasses import dataclass, replace

from .metrics import local_date


@dataclass(frozen=True)
class Check:
    label: str
    body: str            # FROM ... [WHERE ...], shared by the total and the rows
    record_id: str       # SQL expression naming one record
    record_kind: str     # what record_id is: "order", "customer" or "posthog person"
    effect: str          # SQL expression: one record's effect on the variance
    counted: str = "TRUE"  # which rows count as showing the cause (matched-value checks)
    sign: int = 1        # -1 when the cause moves this metric the opposite way
    summable: bool = True  # False where effects cannot be added up (rates, distinct counts)

    def totals_sql(self) -> str:
        if not self.summable:
            effect = "NULL"
        else:
            effect = f"{'-' if self.sign < 0 else ''}coalesce(sum({self.effect}), 0)"
        return f"SELECT count(*) FILTER (WHERE {self.counted}), {effect} {self.body}"

    def rows_sql(self, limit: int) -> str:
        effect = "NULL" if not self.summable else f"{self.sign} * ({self.effect})"
        return f"""
            SELECT record_id, effect FROM (
                SELECT {self.record_id} AS record_id, {effect} AS effect, ({self.counted}) AS counted
                {self.body}
            )
            WHERE counted
            ORDER BY abs(effect) DESC NULLS LAST, record_id
            LIMIT {int(limit)}
        """


def check_defs(tz: str) -> dict[str, list[Check]]:
    k = local_date("k.occurred_at_utc", tz)

    # Orders: Shopify's window set vs Klaviyo's window set, matched on Shopify order id.
    shopify_window = """
        SELECT * FROM fct_order
        WHERE source_of_truth = 'orders_api' AND NOT is_test AND ordered_date_local BETWEEN $start AND $end
    """
    klaviyo_placed_window = f"""
        SELECT * FROM stg_klaviyo_events k
        WHERE k.stream = 'placed_order' AND {k} BETWEEN $start AND $end
    """
    klaviyo_only = f"""
        FROM ({klaviyo_placed_window}) kp
        WHERE kp.source_event_id NOT IN (SELECT shopify_order_id FROM ({shopify_window}))
    """
    shopify_only = f"""
        FROM ({shopify_window}) so
        WHERE so.shopify_order_id NOT IN (SELECT source_event_id FROM ({klaviyo_placed_window}))
    """
    matched = f"""
        FROM ({shopify_window}) so
        JOIN ({klaviyo_placed_window}) kp ON kp.source_event_id = so.shopify_order_id
    """
    klaviyo_only_label = ("Klaviyo Placed Order events with no Shopify order in the window "
                          "(test orders, or the order falls outside the window)")
    shopify_only_label = "Shopify orders with no Klaviyo Placed Order event in the window"

    order_count = [
        Check(klaviyo_only_label, klaviyo_only, "kp.order_name", "order", "1"),
        Check(shopify_only_label, shopify_only, "so.order_name", "order", "-1"),
    ]
    gross_revenue = [
        Check(klaviyo_only_label, klaviyo_only, "kp.order_name", "order", "kp.value"),
        Check(shopify_only_label, shopify_only, "so.order_name", "order", "-so.gross_amount"),
        Check("Matched orders where Klaviyo's value differs from the Shopify total",
              matched, "so.order_name", "order", "kp.value - so.gross_amount",
              counted="kp.value <> so.gross_amount"),
    ]

    # Refunds: Klaviyo's Refunded Order + Cancelled Order events (by event date)
    # vs Shopify's reversed amount on orders placed in the window.
    klaviyo_reversal_window = f"""
        SELECT * FROM stg_klaviyo_events k
        WHERE k.stream IN ('refunded_order', 'cancelled_order') AND {k} BETWEEN $start AND $end
    """
    reversal_matched = f"""
        FROM ({klaviyo_reversal_window}) r
        JOIN ({shopify_window}) so ON so.shopify_order_id = r.source_event_id
    """
    refunds = [
        Check("Orders both cancelled and refunded, which Klaviyo records twice (a Refunded Order and a Cancelled Order event)",
              f"{reversal_matched} WHERE r.stream = 'refunded_order' AND so.is_cancelled",
              "so.order_name", "order", "r.value"),
        Check("Klaviyo refund or cancel events in the window for orders not placed in it",
              f"""FROM ({klaviyo_reversal_window}) r
                  WHERE r.source_event_id NOT IN (SELECT shopify_order_id FROM ({shopify_window}))""",
              "r.order_name", "order", "r.value"),
        Check("Refunds Klaviyo never saw: partial refunds send no Refunded Order event",
              f"""FROM ({shopify_window}) so
                  WHERE NOT so.is_cancelled AND so.refunded_amount > 0
                    AND so.shopify_order_id NOT IN (SELECT source_event_id FROM ({klaviyo_reversal_window}) WHERE stream = 'refunded_order')""",
              "so.order_name", "order", "-so.refunded_amount"),
        Check("Cancelled Shopify orders whose Cancelled Order event falls outside the window",
              f"""FROM ({shopify_window}) so
                  WHERE so.is_cancelled
                    AND so.shopify_order_id NOT IN (SELECT source_event_id FROM ({klaviyo_reversal_window}) WHERE stream = 'cancelled_order')""",
              "so.order_name", "order", "-so.gross_amount"),
        Check("Matched cancellations where Klaviyo's value differs from the Shopify total",
              f"{reversal_matched} WHERE r.stream = 'cancelled_order' AND so.is_cancelled",
              "so.order_name", "order", "r.value - so.gross_amount",
              counted="r.value <> so.gross_amount"),
        Check("Matched full refunds where Klaviyo's value differs from Shopify's refunded amount",
              f"{reversal_matched} WHERE r.stream = 'refunded_order' AND NOT so.is_cancelled",
              "so.order_name", "order", "r.value - so.refunded_amount",
              counted="r.value <> so.refunded_amount"),
    ]
    # net = gross - refunds, so a refund cause moves net the other way.
    net_revenue = gross_revenue + [replace(c, sign=-1) for c in refunds]
    active_customers = [replace(c, summable=False) for c in order_count]

    # Quiz captures: PostHog (other) vs Klaviyo (truth), matched on email.
    p_capture = local_date("email_submitted_at_utc", tz)
    p_tap = local_date("store_clicked_at_utc", tz)
    klaviyo_leads = f"""
        SELECT DISTINCT email_norm, min(occurred_at_utc) AS first_at FROM stg_klaviyo_events k
        WHERE k.stream = 'quiz_completed' AND NOT k.is_test AND {k} BETWEEN $start AND $end
          AND k.email_norm NOT IN (SELECT email_norm FROM internal_emails)
        GROUP BY email_norm
    """
    posthog_people = """
        SELECT * FROM stg_posthog_quiz_people
        WHERE is_production AND NOT is_test
          AND coalesce(email_norm NOT IN (SELECT email_norm FROM internal_emails), TRUE)
    """
    posthog_captures = f"SELECT * FROM ({posthog_people}) WHERE {p_capture} BETWEEN $start AND $end"
    first_posthog = "(SELECT min(first_event_at_utc) FROM stg_posthog_quiz_people WHERE is_production)"

    def customer_of(alias: str) -> str:
        return f"(SELECT min(e.customer_key) FROM email_to_customer e WHERE e.email_norm = {alias}.email_norm)"

    quiz_email_captures = [
        Check("Klaviyo leads recorded before PostHog's first quiz event",
              f"""FROM ({klaviyo_leads}) kl
                  WHERE kl.first_at < {first_posthog}
                    AND kl.email_norm NOT IN (SELECT email_norm FROM ({posthog_captures}) WHERE email_norm IS NOT NULL)""",
              customer_of("kl"), "customer", "-1"),
        Check("Klaviyo leads with no PostHog capture on the same email, after PostHog tracking began",
              f"""FROM ({klaviyo_leads}) kl
                  WHERE kl.first_at >= {first_posthog}
                    AND kl.email_norm NOT IN (SELECT email_norm FROM ({posthog_captures}) WHERE email_norm IS NOT NULL)""",
              customer_of("kl"), "customer", "-1"),
        Check("PostHog captures where the person has no email, so they cannot be matched",
              f"FROM ({posthog_captures}) pc WHERE pc.email_norm IS NULL",
              "pc.person_id", "posthog person", "1"),
        Check("PostHog captures whose email has no Klaviyo lead in the window",
              f"""FROM ({posthog_captures}) pc
                  WHERE pc.email_norm IS NOT NULL AND pc.email_norm NOT IN (SELECT email_norm FROM ({klaviyo_leads}))""",
              "pc.person_id", "posthog person", "1"),
    ]

    # Store taps: Klaviyo (other) vs PostHog (truth), matched on email.
    klaviyo_taps = f"""
        SELECT DISTINCT email_norm FROM stg_klaviyo_events k
        WHERE k.stream = 'quiz_store_clicked' AND NOT k.is_test AND {k} BETWEEN $start AND $end
          AND k.email_norm NOT IN (SELECT email_norm FROM internal_emails)
    """
    posthog_taps = f"SELECT * FROM ({posthog_people}) WHERE {p_tap} BETWEEN $start AND $end"
    quiz_store_taps = [
        Check("Klaviyo store-click profiles with no PostHog store tap on the same email",
              f"""FROM ({klaviyo_taps}) kt
                  WHERE kt.email_norm NOT IN (SELECT email_norm FROM ({posthog_taps}) WHERE email_norm IS NOT NULL)""",
              customer_of("kt"), "customer", "1"),
        Check("PostHog store taps by people with no email (Klaviyo only sees identified profiles)",
              f"FROM ({posthog_taps}) pt WHERE pt.email_norm IS NULL",
              "pt.person_id", "posthog person", "-1"),
        Check("PostHog store taps whose email has no Klaviyo store click",
              f"""FROM ({posthog_taps}) pt
                  WHERE pt.email_norm IS NOT NULL AND pt.email_norm NOT IN (SELECT email_norm FROM ({klaviyo_taps}))""",
              "pt.person_id", "posthog person", "-1"),
    ]
    capture_to_store_tap_rate = [replace(c, summable=False) for c in quiz_store_taps + quiz_email_captures]

    return {
        "order_count": order_count,
        "gross_revenue": gross_revenue,
        "refunds": refunds,
        "net_revenue": net_revenue,
        "active_customers": active_customers,
        "quiz_email_captures": quiz_email_captures,
        "quiz_store_taps": quiz_store_taps,
        "capture_to_store_tap_rate": capture_to_store_tap_rate,
    }


def checks(tz: str) -> dict[str, list[tuple[str, str]]]:
    """(label, totals SQL) per metric, as the reconciliation consumes them."""
    return {metric: [(c.label, c.totals_sql()) for c in defs] for metric, defs in check_defs(tz).items()}
