# Connected Marketing Data QA — architecture and status

**Goal:** One product that connects to ad platforms and commerce/CRM systems, reconciles their data on a schedule, and makes verified metrics available to dashboards and AI clients. The service must not depend on a particular ChatGPT conversation, a user's active browser, or a local laptop.

## Architecture

```text
 Google Ads     Meta Ads     TikTok Ads     Shopify / CRM
       \            |           |            /
         Authorized read-only API adapters
                       |
         Scheduled sync workers + retries
                       |
       Normalized, account-scoped data storage
                       |
         QA / attribution / cohort engine
                       |
     Dashboard, alerts, read-only MCP interface
```

Use platform APIs for reliable scheduled reporting and OAuth. Native platform MCP servers can be complementary tools for interactive investigation; they are not a substitute for a durable background sync, access approvals or a database. Do not let model responses calculate authoritative totals or write ad campaigns. All metrics must be deterministic and reproducible.

## Current implementation: version 0.3 preview

- Local CSV audit and browser UI from v0.2 remain usable without a connection.
- Experimental Google Ads read-only REST adapter: Google OAuth token refresh, campaign/day spend, currency and timezone, paginated results, bounded retries, stable IDs and exact integer micros. The adapter uses v25 documented endpoints. No mutation calls.
- SQLite single-account worker, successful snapshots replaced in a transaction, failed pages leave the previous snapshot intact; sync history is recorded. Run only one scheduler per provider/account in this preview. Multiple provider/account rows are isolated but this is **not a multi-tenant hosted service**.
- Optional read-only STDIO MCP server, fixed configured account/database. The two tools return connection health and cached spend by currency with date coverage. The MCP server uses no advertiser credentials; it never calls the ad platform or mutates the database.
- Synthetic demo and mocked Google replies tested. **No live Google Ads account has been connected or verified.** Meta/TikTok/Shopify/CRM adapters, account connection UI, secure hosted OAuth callback, scheduled hosted deployment and remote authenticated MCP are not implemented yet.

## Demo without credentials

From the repository root (Python 3.10+):

```sh
python -m marketing_data_qa.sync --provider demo --db /tmp/mdqa-demo.sqlite --start 2026-11-01 --end 2026-11-02 --export /tmp/mdqa-demo.csv
python -m pip install -r requirements-mcp.txt
python -m marketing_data_qa.mcp_server --provider demo --account 0000000000 --db /tmp/mdqa-demo.sqlite
```

The last command exposes the tools over STDIO; use a compatible MCP client configured to launch that command. The official SDK is an optional dependency only for MCP; the audit and sync worker still use the standard library.

Example MCP client configuration (adjust interpreter and absolute checkout paths):

```json
{
  "mcpServers": {
    "marketing-data-qa": {
      "command": "/path/to/python",
      "args": ["-m", "marketing_data_qa.mcp_server", "--provider", "demo", "--account", "0000000000", "--db", "/tmp/mdqa-demo.sqlite"],
      "cwd": "/path/to/marketing-data-qa"
    }
  }
}
```

Client configuration formats vary. Never expose the unauthenticated STDIO process directly over public HTTP.

## Configure the first Google Ads connection

1. Create a Google Cloud project, enable Google Ads API and obtain the appropriate API access for the intended reporting use (production access requires approval). Create OAuth client credentials and obtain a refresh token through an authorized OAuth flow for the `https://www.googleapis.com/auth/adwords` scope. Use a Google Ads user with view-only permissions to the selected test account. The scope itself is not limited to reading; account permissions and the adapter's fixed read requests enforce the distinction.
2. The worker expects `GOOGLE_ADS_CLIENT_ID`, `GOOGLE_ADS_CLIENT_SECRET` and `GOOGLE_ADS_REFRESH_TOKEN` in its private server process environment. Do not put secrets in the repository, command arguments, screenshots, MCP client config, or chat. Use a dedicated secrets store or a protected service environment. OAuth enrollment itself is not yet part of the app.
3. Run a single read-only test over a small date range (replace account and zone with authorized settings). No live account is configured by this repository.

```sh
python -m marketing_data_qa.sync --provider google_ads --account 1111111111 --timezone Europe/Moscow --db /private/mdqa/spend.sqlite --lookback-days 7
```

Use `--manager 2222222222` for an authorized manager account when required. Dates use the specified account timezone and exclude the current partial day. The API response also records the actual account timezone; verify that it matches your configured timezone. Use explicit `--start` and `--end` for one-time historical verification. The preview limits each run to 91 days. Confirm data against Ads Manager, including currency and date boundaries, before relying on it.

4. After verifying, run the same command under a dedicated server-side scheduled job (e.g. systemd timer or cloud scheduled container) every 6 hours. Keep the server online, credentials in a protected environment and the SQLite file on a persistent private volume. Set restrictive file permissions, prevent overlapping runs for each account, alert on failures and back up the database. A successful zero-row fetch is distinct from no data fetched; MCP reports coverage and the latest overlapping run status. If the configured job has stopped, check the last-success timestamp. This is not a provisioned hosting service.
5. Optional `--export /private/mdqa/ads.csv` creates a snapshot compatible with the CSV audit. Its campaign key is `google_ads:<account_id>:<campaign_id>` to prevent name collisions. CRM and commerce data must be mapped to the same stable keys; missing attribution must stay unknown, not assigned by approximate name. CSV export is transitional, not the planned product workflow.

## Integration order and authorization

| Platform | Intended background source | Authorization / dependency |
|---|---|---|
| Google Ads | Google Ads API; spend by campaign/day | Authorized OAuth client + appropriate Cloud project access; Google also offers a native MCP server. |
| Meta Ads | Marketing API Ads Insights | Read access to authorized ad accounts; review/advanced access may be required when serving external businesses. |
| TikTok Ads | Business reporting API | TikTok developer/app authorization and reporting scopes; official TikTok MCP supports authorized custom agents. |
| Shopify | GraphQL Admin API transactions, orders, refunds | Merchant-installed app and narrowly scoped access; offline/application-only token flow; protected customer data approval and older-order access may apply. |
| CRM | Vendor-specific API (e.g. amoCRM) | Explicit workspace grant, lead status history and payment source if available. |

Official developer references:
- [Google Ads: REST searches](https://developers.google.com/google-ads/api/rest/common/search), [access levels](https://developers.google.com/google-ads/api/docs/api-policy/access-levels), [MCP server](https://developers.google.com/google-ads/api/docs/developer-toolkit/mcp-server), [OAuth](https://developers.google.com/identity/protocols/oauth2/web-server)
- [Meta Marketing API](https://developers.facebook.com/documentation/ads-commerce/marketing-api) and [Insights](https://developers.facebook.com/docs/marketing-api/insights/v9.0)
- [TikTok reporting API](https://business-api.tiktok.com/portal/docs/run-a-synchronous-report/v2.0), [MCP authorization](https://business-api.tiktok.com/portal/docs/mcp-authorization/v1.3)
- [Shopify scopes](https://shopify.dev/docs/apps/build/authentication-authorization/manage-access-scopes), [access tokens](https://shopify.dev/docs/apps/build/authentication-authorization/access-tokens), [MCP](https://shopify.dev/docs/api/shopify-mcp)
- [Official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)

## Acceptance criteria before multi-user SaaS

- Install/authorize once per organization; use vendor OAuth with refresh/reauthorization/revocation. Never request a user's account password. Support disconnect and deletion.
- Keep credentials encrypted in a managed secret store, never return secrets to models; use tenant-specific row authorization, scoped service identities, audit logs, protected backups, HTTPS and authenticated remote APIs/MCP.
- Normalize account timezone, currencies, provider campaign IDs, click/UTM identifiers, lead and order IDs, payment/refund transaction IDs. Deduplicate by stable source keys, handle amended or late data, paginate completely and re-fetch mutable reporting windows; never mix currencies or mistake provider conversions for actual cash.
- Validate freshness, completeness, referential integrity and reconciled totals before reporting. Include missing/unmatched data and source-specific last success. No claim about customer CAC until attribution and complete prior payer history are verified. Net payment/revenue attribution and refunds require a separately tested ledger.
- Only then expose a web dashboard and alerting, with independently authenticated read-only MCP tools. Keep the local offline mode available. No advertising write paths in the initial product.

Next build: finish the first real read-only Google account smoke test with authorized test credentials; add Meta and TikTok spend adapters under the same normalized contract; add Shopify/CRM source adapters and explicit attribution mapping; build multi-tenant OAuth management and remote deployment only after these work. Avoid a dozen untested integrations.
