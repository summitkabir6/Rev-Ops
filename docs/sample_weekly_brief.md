# Sample output from the analyst layer

Both samples below were produced by running the commands shown against the synthetic rows in
`data/sample/`, with no API credentials set. That is the offline path: the same SQL output and the
same four read-only tools the model uses, rendered without a model. It is what CI produces on every
run. With credentials set, the findings table and the answers are written by the model instead, and
every figure in them is checked against these same tool outputs before it is shown.

No real order, customer or revenue figure appears here.

## 1. Weekly executive brief

`./run.sh report --dry-run --explain`

---

### Weekly executive brief, 2026-10-26 to 2026-11-01

**Net revenue was 5,837.23 this week, a change of -527.61 (-8.3%) on the prior week; 4 variances need attention (3 critical, 1 warn) and all count and money variance is explained by known causes.**

**Unexplained variance: none.** Every count and money variance is fully accounted for by a known cause.

#### Key findings

| metric | severity | owner | what happened | next step |
| --- | --- | --- | --- | --- |
| Refunds and cancellations | critical | Finance | Klaviyo is off by 285.53 (100.00%) against Shopify, the source of truth. Largest cause: Orders both cancelled and refunded, which Klaviyo records twice (a Refunded Order and a Cancelled Order event) (1 records, effect 285.53, 100.0% of the variance), e.g. #5047. | Report refunds from Shopify only, and review the listed orders before closing the week. |
| Net revenue | warn | Finance | Klaviyo is off by -285.53 (4.89%) against Shopify, the source of truth. Largest cause: Orders both cancelled and refunded, which Klaviyo records twice (a Refunded Order and a Cancelled Order event) (1 records, effect -285.53, 100.0% of the variance), e.g. #5047. | Report net revenue from Shopify only; the gap follows from the refund and order variances above. |
| Quiz email captures | critical | Engineering | PostHog is off by -1 (10.00%) against Klaviyo, the source of truth. Largest cause: Klaviyo leads with no PostHog capture on the same email, after PostHog tracking began (1 records, effect -1, 100.0% of the variance), e.g. c_f8657ca70a15. | Check that the quiz identifies the visitor in PostHog at the email step for the listed leads. |
| Capture to store-tap rate (%) | critical | Growth/GTM | Klaviyo is off by -3.30 (9.91%) against PostHog, the source of truth. Largest cause: Klaviyo leads with no PostHog capture on the same email, after PostHog tracking began (1 records), e.g. c_f8657ca70a15. | Quote the PostHog rate; the Klaviyo rate inherits the capture and tap gaps above. |

#### The numbers behind it

Straight from SQL. Nothing in this section was written by a model.

| metric | this week | prior week | change | source of truth |
| --- | ---: | ---: | ---: | --- |
| Orders | 13 | 17 | -4 (-23.5%) | shopify |
| Gross revenue | 6,122.76 | 6,541.72 | -418.96 (-6.4%) | shopify |
| Refunds and cancellations | 285.53 | 176.88 | 108.65 (+61.4%) | shopify |
| Net revenue | 5,837.23 | 6,364.84 | -527.61 (-8.3%) | shopify |
| Active customers | 13 | 17 | -4 (-23.5%) | shopify |
| Quiz email captures | 10 | 5 | 5 (+100.0%) | klaviyo |
| Quiz app-store taps | 3 | 2 | 1 (+50.0%) | posthog |
| Capture to store-tap rate (%) | 33.30 | 40 | -6.70 (-16.8%) | posthog |

##### Variance by known cause

- **Refunds and cancellations**: klaviyo is off by 285.53 (100.00%) against shopify, critical.
  - Orders both cancelled and refunded, which Klaviyo records twice (a Refunded Order and a Cancelled Order event) (1 records, effect 285.53, 100.0% of the variance), e.g. #5047
  - Explained: 285.53 of 285.53. Unexplained: 0.
- **Net revenue**: klaviyo is off by -285.53 (4.89%) against shopify, warn.
  - Orders both cancelled and refunded, which Klaviyo records twice (a Refunded Order and a Cancelled Order event) (1 records, effect -285.53, 100.0% of the variance), e.g. #5047
  - Explained: -285.53 of -285.53. Unexplained: 0.
- **Quiz email captures**: posthog is off by -1 (10.00%) against klaviyo, critical.
  - Klaviyo leads with no PostHog capture on the same email, after PostHog tracking began (1 records, effect -1, 100.0% of the variance), e.g. c_f8657ca70a15
  - Explained: -1 of -1. Unexplained: 0.
- **Capture to store-tap rate (%)**: klaviyo is off by -3.30 (9.91%) against posthog, critical.
  - Klaviyo leads with no PostHog capture on the same email, after PostHog tracking began (1 records), e.g. c_f8657ca70a15

---

Week runs Monday to Sunday, America/Toronto, compared with 2026-10-19 to 2026-10-25. Data: synthetic sample.
Generated 2026-12-14 01:22. Rendered without a model, from the SQL output and a fixed playbook: no API credentials were set.

---

## 2. Q&A transcript

```text
$ ./run.sh ask --dry-run --offline --start 2026-09-29 --end 2026-11-02 "Why is there a refund variance between Klaviyo and Shopify?"
[offline, no model: output of check_known_cause_breakdown]
Refunds and cancellations, 2026-09-29 to 2026-11-02. Source of truth: shopify.
klaviyo is off by 541.06 (72.34%), critical. Known causes:
  - Orders both cancelled and refunded, which Klaviyo records twice (a Refunded Order and a Cancelled Order event) (1 records, effect 285.53, 52.8% of the variance)
  - Klaviyo refund or cancel events in the window for orders not placed in it (1 records, effect 285.53, 52.8% of the variance)
  - Refunds Klaviyo never saw: partial refunds send no Refunded Order event (3 records, effect -30, -5.5% of the variance)
  Explained: 541.06 of 541.06. Unexplained: 0.

$ ./run.sh ask --dry-run --offline --start 2026-09-29 --end 2026-11-02 "Which specific orders caused the refund discrepancy?"
[offline, no model: output of get_top_variance_orders]
Records behind the Refunds and cancellations variance, 2026-09-29 to 2026-11-02 (other system minus shopify (source of truth)):
  Orders both cancelled and refunded, which Klaviyo records twice (a Refunded Order and a Cancelled Order event) (1 of 1 shown, by order):
    #5047  effect 285.53
  Klaviyo refund or cancel events in the window for orders not placed in it (1 of 1 shown, by order):
    #4990  effect 285.53
  Refunds Klaviyo never saw: partial refunds send no Refunded Order event (3 of 3 shown, by order):
    #5005  effect -10
    #5022  effect -10
    #5040  effect -10

$ ./run.sh ask --dry-run --offline --start 2026-09-29 --end 2026-11-02 "Which system is the source of truth for quiz email captures?"
[offline, no model: output of explain_metric_definition]
Quiz email captures: Distinct people who gave an email on the quiz. Test and internal addresses are excluded.
Source of truth: klaviyo. Also measured in: posthog.
Dates are cut in America/Toronto.
Alert rule (count): Any difference from the source of truth is a warning; above 5.0% it is critical.
Set in config/settings.yml.
Only traffic from the production host counts; preview domains are filtered out. Production host: quiz.gymarmy.app.

$ ./run.sh ask --dry-run --offline --start 2026-09-29 --end 2026-11-02 "How do the numbers look overall?"
[offline, no model: output of get_reconciliation_overview]
Reconciliation, 2026-09-29 to 2026-11-02 (America/Toronto):
  Orders: 59 in shopify (source of truth)
      klaviyo: 60, variance 1, 1.69%, warn
  Gross revenue: 23,868.30 in shopify (source of truth)
      klaviyo: 24,015.19, variance 146.89, 0.62%, ok
  Refunds and cancellations: 747.95 in shopify (source of truth)
      klaviyo: 1,289.01, variance 541.06, 72.34%, critical
  Net revenue: 23,120.35 in shopify (source of truth)
      klaviyo: 22,726.18, variance -394.17, 1.70%, warn
  Active customers: 59 in shopify (source of truth)
      klaviyo: 60, variance 1, 1.69%, warn
  Quiz email captures: 40 in klaviyo (source of truth)
      posthog: 37, variance -3, 7.50%, critical
  Quiz app-store taps: 10 in posthog (source of truth)
      klaviyo: 7, variance -3, 30.00%, critical
  Capture to store-tap rate (%): 27 in posthog (source of truth)
      klaviyo: 17.50, variance -9.50, 35.19%, critical
```
