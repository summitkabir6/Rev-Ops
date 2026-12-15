<div align="center">

# Finance & Business Systems Engineering

**Production systems for order automation, dynamic rate calculation, multi-layer tariff logic, multi-source reconciliation, and growth instrumentation**

[![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-production-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![AWS](https://img.shields.io/badge/AWS-production-232F3E)](https://aws.amazon.com/)
[![DuckDB](https://img.shields.io/badge/DuckDB-SQL-FFF000?logo=duckdb&logoColor=white)](https://duckdb.org/)
[![pytest](https://img.shields.io/badge/tests-pytest-0A9EDC?logo=pytest&logoColor=white)](https://docs.pytest.org/)
[![GitHub Actions](https://img.shields.io/badge/GitHub_Actions-weekly_run-2088FF?logo=githubactions&logoColor=white)](https://github.com/features/actions)

[Demo Video](https://github.com/user-attachments/assets/416548e5-cd9b-47bc-ba11-592d394b07ca) · [Architecture](docs/order-automation-architecture.md) · [Reconciliation](#-reconciliation-real-run-example) · [Running](#-running)

</div>

https://github.com/user-attachments/assets/416548e5-cd9b-47bc-ba11-592d394b07ca

---

## 🎬 Overview

This repository documents and implements the operational data and decision layer built for a direct-to-consumer fitness equipment business. The primary system automates the path from Shopify order to customer-facing shipping price to fulfillment to delivery, incorporating real package characteristics, destination, and full tariff stacks (including Section 232 metal-content duties). Supporting systems provide independent reconciliation across data sources and event-level measurement of the customer journey.

**What is in this repository.** The order engine runs in production in a private codebase, so its rate tables, costs and integrations are not published. Here you will find:

| Part | In this repo |
|---|---|
| Order automation engine | Its architecture, plus a **runnable reference slice** of the calculation path (BOM, cartonization, tariff stack, freight, price, audit record) on an invented catalog: [`src/engine/`](src/engine/) |
| Multi-source reconciliation | The full pipeline, with tests and a weekly CI run: [`src/ingest/`](src/ingest/), [`src/model/`](src/model/), [`src/reconcile/`](src/reconcile/) |
| Analyst layer | The full read-only agent, with guardrail tests: [`src/agent/`](src/agent/) |

---

## ⚙ Core System: Order Automation, Dynamic Shipping & Tariff Engine

The central system replaces manual or static shipping and duty calculations with a deterministic pipeline that:

- Explodes Shopify listings into component-level BOMs
- Looks up physical properties (weights, carton profiles) and customs attributes (HTS, country of origin, metal content value)
- Calculates the correct tariff stack on a per-SKU basis
- Computes dynamic freight rates from billable weight, dimensional weight, lane, and surcharges
- Returns a final shipping price, creates the shipment via Freightcom, and triggers downstream notifications and audit records

### ▶ Reference Implementation (runnable)

[`src/engine/`](src/engine/) implements the calculation path described here. Every weight, value and freight rate in its catalog ([`data/sample/engine/catalog.yml`](data/sample/engine/catalog.yml)) is invented; the logic and the guardrails are the point.

`./run.sh quote --listing NUO80-PAIR-STAND --dest US`

```text
Quote: 1 x NUO80-PAIR-STAND to US, rules as of 2026-11-03 (sample-2026-11)

Components: 2 x NUO80, 1 x NUOSTAND

Packages:
  CTN_NUO80  actual   84.0 lb   dimensional  14.39 lb   billable  84 lb
  CTN_NUO80  actual   84.0 lb   dimensional  14.39 lb   billable  84 lb
  CTN_STAND  actual   40.0 lb   dimensional  41.44 lb   billable  42 lb

Duty:
  NUO80     MFN      4.6% of full_entered_value  2 x  120.00 =    11.04
  NUO80     S301     7.5% of full_entered_value  2 x  120.00 =    18.00
  NUO80     S232      50% of metal_content_only  2 x   38.00 =    38.00
  NUO80     IEEPA     20% of full_entered_value  2 x  120.00 =    48.00
  NUOSTAND  MFN      4.6% of full_entered_value  1 x   45.00 =     2.07
  NUOSTAND  S301     7.5% of full_entered_value  1 x   45.00 =     3.38
  NUOSTAND  S232      50% of metal_content_only  1 x   30.00 =    15.00
  NUOSTAND  IEEPA     20% of full_entered_value  1 x   45.00 =     9.00

Freight:
  base lane rate                        199.50
  ADDL-HANDLING-WEIGHT (CTN_NUO80)       18.00
  ADDL-HANDLING-WEIGHT (CTN_NUO80)       18.00
  fuel surcharge                         28.93
  residential delivery                    5.25

Freight total                           269.68
Duty total                              144.49
Expected cost                           414.17
Margin buffer                            33.13
Customer price                          447.30

Decision: auto_book
Audit input hash: faae4b2b0f1b10de
```

In this example Section 232 comes to 53.00 on metal content. Charged on the full entered value it would be 142.50. The engine cannot produce the second number:

| Guardrail | Tested in [`tests/test_engine.py`](tests/test_engine.py) |
|---|---|
| Section 232 only ever uses metal content as its base | A rule set that puts 232 on full entered value is refused at load |
| No silent fallback when data is missing | A metal part with no metal-content value, an unknown listing or a component missing from the SKU master stops the quote |
| Rules are versioned by effective date | The same order quoted on an earlier date uses the rates in force then; an expired or overlapping rule set stops the quote |
| Billable weight is never understated | Greater of actual and dimensional weight, rounded up, per carton |
| Margin floor | A price below freight plus duty is refused, not booked |
| Replayable | The same inputs always produce the same audit record, which carries an input hash and the rule set version |

Not included: Shopify intake, rate shopping across carriers, Freightcom booking and Klaviyo events, which need live accounts.

### 🗄 Data Model (selected)

| Table / Source | Grain | Purpose |
|---|---|---|
| `sku_master` | one row per component | Weight, carton profile, HTS, COO, unit cost |
| `listing_bom` | one row per listing × component | Explodes singles, pairs, pair+stand into quantities |
| `material_content_232` | one row per SKU × metal | Aluminum/steel content value used as the **only** base for Section 232 duty |
| `tariff_rules` | one row per tariff line | MFN, Section 301, Section 232, IEEPA reciprocal — rates, bases, refund status |
| `carton_profiles` + rate inputs | carton / parameter | Dimensional weight divisors, surcharge thresholds, observed lane rates |
| Freightcom shipments & charge lines | shipment / charge | Quoted vs billed for variance attribution |

### 🧰 Technical Stack

| Layer | Technology | Purpose |
|---|---|---|
| Order intake | Shopify Admin API + webhooks (`orders/create`, `orders/updated`) | Real-time order capture |
| Orchestration | Python (FastAPI) | Workflow orchestration, retries, observability |
| Data store | PostgreSQL (primary) + Redis (cache) | SKU master, BOM, rules, audit log |
| Rules engine | Versioned config (YAML/JSON in DB or Git) + Python evaluator | Tariffs, shipping rules, surcharges |
| External integrations | Freightcom API, Klaviyo API, (optional) UPS/FedEx rate APIs | Booking, tracking, notifications |
| Observability | Structured logging + metrics (Prometheus/Grafana or PostHog) + alerting | Variance, failure rates, margin leakage |
| Deployment | AWS, containerized (Docker), with CI/CD | Production reliability |

The table above is the production stack: the engine runs as a FastAPI service on AWS. The reconciliation pipeline in this repository runs on Python 3.11, DuckDB and SQL, with pytest and a weekly GitHub Actions run. The analyst layer adds pydantic and the Anthropic SDK as an optional extra.

Fail-closed guardrails: the system refuses to auto-quote or auto-book on a missing or incomplete BOM, missing Section 232 metal-content data, an expired or mismatched tariff rule set, a billable-weight failure, no valid carrier option, a customer price below expected carrier cost + duty, or an order that fails validation.

Full production architecture, data model, parameters and guardrails: [docs/order-automation-architecture.md](docs/order-automation-architecture.md)

### 🔄 End-to-End Flow

```mermaid
flowchart TD
    A[Shopify Order] --> B[Parse listing → BOM explosion]
    B --> C[Resolve component SKUs]
    C --> D[Lookup physical attrs + carton profile]
    C --> E[Lookup customs attrs + 232 content]
    D --> F[Cartonize & compute billable weight]
    E --> G[Calculate tariff stack]
    F --> H[Calculate dynamic freight rate]
    G --> I[Combine into final shipping price]
    H --> I
    I --> J[Create Freightcom shipment]
    J --> K[Generate label + tracking]
    K --> L[Trigger Klaviyo events]
    K --> M[Write audit record<br/>quoted vs expected cost]
```

### 📦 SKU → BOM → Cartonization

```mermaid
flowchart LR
    subgraph Listing
        L1[Shopify Listing<br/>e.g. NUO80 Pair + Stand]
    end
    subgraph BOM
        B1[NUO80 × 2]
        B2[NUOSTAND × 1]
    end
    subgraph Cartons
        C1[CTN_NUO80<br/>dims · gross weight]
        C2[CTN_STAND<br/>dims · gross weight]
    end
    L1 --> B1
    L1 --> B2
    B1 --> C1
    B2 --> C2
    C1 --> W["Billable weight<br/>max(actual, dim)"]
    C2 --> W
```

### 🧾 Tariff Calculation Path (U.S. orders)

```mermaid
flowchart TD
    SKU[Component SKU] --> ATTR[Entered value<br/>COO · HTS · 232 content $]
    ATTR --> MFN[MFN on full entered value]
    ATTR --> S301[Section 301 on full entered value]
    ATTR --> S232{232 metal content?}
    S232 -->|Yes| S232DUTY[232 duty<br/>on metal content $ only]
    S232 -->|No| ZERO[0]
    ATTR --> RECIP[IEEPA reciprocal<br/>when applicable]
    MFN --> TOTAL[Total duty]
    S301 --> TOTAL
    S232DUTY --> TOTAL
    ZERO --> TOTAL
    RECIP --> TOTAL
```

Section 232 is computed exclusively from the metal content value stored in `material_content_232`, never from the full commercial invoice value. This produces an auditable number that can be compared against carrier 7501 lines and supports post-entry corrections when the carrier has charged on the wrong base.

### 🚚 Dynamic Shipping Rate Logic

```mermaid
flowchart TD
    PKG[Cartonized packages] --> ACT[Actual weight]
    PKG --> DIM[Dimensional weight<br/>L×W×H / divisor]
    ACT --> BILL["Billable weight<br/>max(actual, dim)"]
    DIM --> BILL
    BILL --> BASE[Base lane rate<br/>carrier + service + zone]
    BILL --> SUR[Surcharges<br/>add’l handling · oversize · fuel]
    BASE --> QUOTE[Final freight quote]
    SUR --> QUOTE
    QUOTE --> MARGIN[Customer price<br/>= quote + duty + margin buffer]
```

The same engine produces both the customer-facing quote and the expected carrier cost, so margin is protected in real time and later variances can be explained.

### 📈 Impact

In production the system handles up to about CAD $90,000 of transactions a month and has completed approximately 7,500 orders to date.

After deployment, it eliminated manual rate calculation for the majority of orders, reduced fulfillment exceptions caused by incorrect weights or duty estimates, and improved contribution margin on cross-border orders by protecting against under-quoted shipping and over-charged tariffs. Every quote and shipment is written to an audit table that supports the reconciliation layer described below.

---

## 🔍 Supporting Layer: Multi-Source Reconciliation & Growth Instrumentation

In addition to the order automation engine, the system performs independent reconciliation across Shopify, Klaviyo, and PostHog and instruments the full customer journey.

### 📊 Reconciliation (real run example)

`./run.sh reconcile --start 2026-07-05 --end 2026-11-02`

| metric | compared | variance vs source of truth | severity |
| --- | --- | ---: | --- |
| order count | Klaviyo vs Shopify | 0.00% | ok |
| gross revenue | Klaviyo vs Shopify | 0.00% | ok |
| refunds | Klaviyo vs Shopify | 11.08% | critical |
| net revenue | Klaviyo vs Shopify | 2.75% | warn |
| active customers | Klaviyo vs Shopify | 0.00% | ok |
| quiz email captures | PostHog vs Klaviyo | 1.84% | warn |
| quiz store taps | Klaviyo vs PostHog | 37.50% | critical |

Every count and money exception is fully explained by known causes (unexplained: 0). The refund variance, for example, is entirely accounted for by differences in how cancelled vs partially refunded orders are timestamped and valued between the two systems.

### 📡 Instrumentation

Event-level tracking covers:

- Paid acquisition funnels (ad → landing → quiz → email capture → store)
- Order and packaging touchpoints
- Lifecycle email automation (Klaviyo) with deliverability controls
- The measurement layer that ties the above together

This produces the metrics used for engagement, drop-off, and iteration.

### 🤖 Analyst Layer: Executive Brief & Self-Serve Q&A

The reconciliation answers "do the systems agree, and if not, why" in SQL. The analyst layer puts that in front of people who do not read SQL, in two ways that share the same four read-only tools:

- **Weekly executive brief**: `./run.sh report --explain` triages every `warn` and `critical` variance, names the cause and the orders behind it, and assigns an owner (Finance, Growth/GTM, Fulfillment/Ops or Engineering).
- **Plain-English Q&A**: `./run.sh ask "Which specific orders caused the refund discrepancy?"` for one question, or `./run.sh ask --interactive` for a session.

SQL stays the only source of numbers. The model never queries the warehouse freely and never does arithmetic:

| Guardrail | How it is enforced |
|---|---|
| No free-form SQL | The model can call four fixed, parameterised tools and nothing else ([`src/agent/tools.py`](src/agent/tools.py)) |
| Read-only | The warehouse is reopened read-only before the agent starts, so DuckDB itself rejects any write |
| No invented or calculated figures | Every number in a model answer must appear in a tool output; if one does not, the answer is retried, then rejected ([`src/agent/schemas.py`](src/agent/schemas.py)) |
| Facts are not the model's to state | Severity and the unexplained-variance flag are copied from the SQL output; the model writes only the cause summary, next step and owner |
| No personal data | Tools return order names and customer keys, never an email address |
| Always produces output | With no API credentials, or if a model draft fails verification, the brief is rendered from the SQL output alone. CI runs this path |

Sample brief and Q&A transcript, generated from the synthetic data: [docs/sample_weekly_brief.md](docs/sample_weekly_brief.md)

---

## 📁 Repository Layout

- `src/engine/` — order engine reference slice: BOM, cartonization, tariff stack, freight, quote and audit record
- `src/ingest/` — connectors for Shopify, Klaviyo, PostHog
- `src/reconcile/` — variance detection and known-cause attribution
- `src/report/` — the weekly report
- `src/agent/` — read-only tools, guardrails, executive brief and Q&A CLI
- `src/model/` — SQL models for orders, sends, and funnels
- `config/` — settings and internal email filters
- `data/sample/` — synthetic samples for local runs, including the engine's invented catalog

---

## 🏃 Running

```bash
./run.sh quote --listing NUO80-PAIR-STAND --dest US      # order engine reference slice
./run.sh reconcile --start 2026-07-05 --end 2026-11-02
./run.sh report --dry-run --explain     # weekly report + executive brief, from the synthetic sample
./run.sh ask --dry-run "Why is there a refund variance between Klaviyo and Shopify?"
```

The analyst layer is an optional install (`pip install -e ".[agent]"`). It uses the model when Anthropic API credentials are present and renders offline otherwise.

See `Makefile` and `run.sh` for additional targets.

---

## 📝 Notes

- The order automation engine runs in production in a private codebase. This repository documents its architecture and implements a reference slice of its calculation path on synthetic data, alongside the full reconciliation and analyst layers.
- Sensitive rate tables, exact cost figures, and customer data are intentionally omitted.
- Tariff and shipping logic is described at the level needed to understand the system; production implementations contain additional edge-case handling and dispute workflows.
- The order automation engine and the reconciliation layer share the same identity-resolution and audit primitives so that a quoted rate, a billed charge, and a customer-facing price can be traced to the same component-level inputs.
