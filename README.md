# Marketing Data QA

A local-first, dependency-free Python utility that audits ad-spend, CRM lead and payment CSV exports before calculating acquisition-cohort metrics. It is designed for marketers who need to reconcile reports without multiplying revenue through database joins or mistaking repeat payments for new customers.

## Connected service preview (v0.3)

A new optional direct Google Ads sync worker and read-only MCP interface are available. They can be run on an independent server via a scheduler, with SQLite snapshots and synthetic/demo tests. See [connected service architecture and setup](docs/connected-service.md). Live provider authorization and hosting are not configured; other provider integrations are planned. The offline CSV workflow remains available.

Each sync first verifies the account ID, currency and reporting timezone through a separate customer metadata query, even if there are no campaign rows. Rolling runs use completed dates in the actual account timezone; an optional explicit timezone is a strict assertion, not a date override. Cached metadata and spend are committed together, and mismatches preserve the last successful snapshot. MCP distinguishes fetched dates from independently metadata-verified dates so older snapshots are not silently promoted to verified coverage.

## What it checks

- Duplicate IDs and conflicting duplicate records; exact duplicates are collapsed and conflicting keys excluded.
- Malformed rows, missing attribution matches, orphan payments, impossible payment dates, currency mismatches and ambiguous first-payment attribution.
- Cohort maturity, payments after the report cutoff date, and an empty selected cohort (reported as an error, not a clean reconciliation).
- Spend, CPL, cost per paying lead, observed new-payer CAC and cohort ROAS by campaign and currency.

The offline audit needs no API keys, uploads, accounts, analytics trackers or external services. The input data is processed locally. The optional sync worker separately requires authorized platform access. The JSON output includes line numbers, counts and campaign-level aggregates, not raw customer IDs. Keep real input files and reports outside this repository.

## Quick start — browser interface

Python 3.10 or later. [Download the ZIP](https://github.com/ArtemK-on/marketing-data-qa/archive/refs/heads/main.zip) or clone this repository and unpack it. Open a terminal in its root and run:

```bash
python -m marketing_data_qa.web
```

On macOS/Linux use `python3` if `python` is unavailable; on Windows use `py -3` if needed. Your default browser opens a local page. Select the three CSVs, choose the cohort dates and payment window, and click **Run audit**. The example button loads synthetic data; download HTML or JSON results directly. No external server or Python packages are required. The local server listens only on 127.0.0.1 on a random port, doesn't write input to disk, and rejects requests from other web origins. The browser may retain downloads, so handle reports as sensitive business information. Up to 20 MiB per combined request. Ctrl+C in the terminal stops the server.

## Command-line interface

For repeatable jobs and automation, run:

```bash
python -m marketing_data_qa --ads examples/ads.csv --leads examples/leads.csv --payments examples/payments.csv --start 2026-11-01 --end 2026-11-02 --as-of 2026-12-31 --window-days 30 --output report.json --html report.html
```

Open `report.html` in your browser. The included synthetic example flags a duplicated payment and reports search spend $200/revenue $350, and social spend $100/revenue $500, without multiplying costs or counting the duplicated payment twice.

## Input contract

Use UTF-8 comma-separated CSV (a BOM is accepted), ISO dates (YYYY-MM-DD), decimal amounts with a period, and consistent channel/campaign labels. Export all relevant prior lead/payment history if you want new-customer CAC rather than an incomplete observed proxy.

| File | Required columns | Grain |
|---|---|---|
| ads.csv | date, channel, campaign, currency, spend | one aggregate per date/channel/campaign/currency |
| leads.csv | lead_id, customer_id, created_at, channel, campaign, currency | one row per lead |
| payments.csv | payment_id, lead_id, paid_at, currency, amount | one row per positive payment |

Identifiers should be stable pseudonymous keys, not names, emails or phone numbers. Attribution labels are trimmed and case-insensitive. Currency codes are normalized to uppercase three-letter strings, not converted. Payment and lead currencies must match. Aggregate ad rows to the declared grain before exporting. Negative values/refunds are flagged rather than silently netted.

## How metrics work

The selected period is inclusive. Spend is summed in that period, and leads are selected by their creation date. Payments are attributed only if linked to those leads and made by both the as-of date and the end of each lead's window (D0 through D30 by default). Prior valid payments are searched across **all supplied history**; customers with their first observed payment in the cohort window count once, even with installments. Tied first-payment dates across multiple leads are ambiguous and excluded from new-payer counts.

CPL = spend / leads; cost per paying lead = spend / unique paid leads; observed new-payer CAC = spend / distinct observed first-paying customers; cohort ROAS = linked cohort revenue / spend. Zero denominators return null. No matched ad group means CAC/CPL are unknown. A cohort is mature when the final acquisition day has completed its window. Any error makes the report provisional. Exit 0 means generated with no errors (warnings may remain), 1 means data errors detected, 2 means execution/input format failure. Monetary values and ratios are decimal strings, and no currency totals are combined.

The tool is not an attribution model or accounting system: it does not establish causal ad effects, reconcile platform-reported conversions, model refunds/taxes, or prove that a customer's first observed payment is their first-ever payment. Missing source history or omitted ad rows may still bias results. Compare to the source systems before making budget decisions.

## Tests

```bash
python -m unittest discover -s tests -v
```

## Contributing

Please report reproducible issues using synthetic data only. Describe what you expected, what happened, the command and Python version. Small pull requests with tests are welcome. Do not post real CRM exports or secrets.

Next roadmap: live Google Ads test, Meta/TikTok and Shopify/CRM integrations, stable attribution mappings, refunds, and secure hosted operation. These are proposed enhancements, not implemented functionality. Feedback from real marketing workflows will drive prioritization.

## Release notes

- **0.3.0**: experimental Google Ads sync worker, atomic cached snapshots, optional read-only STDIO MCP tools, deployment roadmap. Live authorization not tested.
- **0.2.0**: local browser interface, synthetic demo, HTML/JSON downloads, HTTP request validation and automated interface smoke tests.
- **0.1.0**: initial command-line auditor and synthetic example.

## License

MIT.
