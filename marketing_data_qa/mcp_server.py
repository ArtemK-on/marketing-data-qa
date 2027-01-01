"""Optional read-only MCP adapter for an existing single-account sync database."""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
import sqlite3

from .sync import account_id, DATE_PATTERN


def read_db(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro",uri=True,timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def run_dict(row):
    if not row:
        return None
    result = dict(row)
    # A rolling metadata failure has no verified date range. Old DB columns
    # are NOT NULL; the worker uses empty strings only as an internal sentinel.
    for key in ("start","end"):
        if key in result and result[key] == "":
            result[key] = None
    return result


def last_successful_metadata(db, provider, account):
    # Older v0.3 databases never independently verified account metadata. Keep
    # the read-only MCP compatible without creating/altering tables.
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='account_metadata'").fetchone()
    if not exists:
        return None
    row = db.execute("SELECT currency,timezone,verified_at,last_success_run FROM account_metadata WHERE provider=? AND account=?",
                     (provider,account)).fetchone()
    return dict(row) if row else None


def health(path, provider, account):
    with closing(read_db(path)) as db:
        db.execute("BEGIN")
        run = db.execute(
            "SELECT start,end,started_at,finished_at,status,rows FROM sync_runs "
            "WHERE provider=? AND account=? ORDER BY id DESC LIMIT 1",
            (provider,account)
        ).fetchone()
        success = db.execute(
            "SELECT finished_at FROM sync_runs WHERE provider=? AND account=? AND status='success' ORDER BY id DESC LIMIT 1",
            (provider,account)
        ).fetchone()
        metadata = last_successful_metadata(db,provider,account)
    return {"provider":provider,"latest_run":run_dict(run),
            "last_success_at":success[0] if success else None,
            "last_successful_account_metadata":metadata}


def summary(path, provider, account, start, end):
    if not DATE_PATTERN.fullmatch(start) or not DATE_PATTERN.fullmatch(end):
        raise ValueError("Use ISO dates YYYY-MM-DD")
    first,last = date.fromisoformat(start),date.fromisoformat(end)
    if first>last or (last-first).days>365:
        raise ValueError("Select a date range of at most 366 days")
    covered=set()
    verified=set()
    amounts=defaultdict(int)
    counts=defaultdict(int)
    with closing(read_db(path)) as db:
        db.execute("BEGIN")
        has_run_metadata=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_run_metadata'").fetchone()
        if has_run_metadata:
            intervals=db.execute("SELECT s.start,s.end,m.run_id IS NOT NULL AS metadata_verified FROM sync_runs s "
                                 "LEFT JOIN sync_run_metadata m ON m.run_id=s.id WHERE s.provider=? AND s.account=? "
                                 "AND s.status='success' AND s.start<=? AND s.end>=? ORDER BY s.id",
                                 (provider,account,end,start)).fetchall()
        else:
            intervals=db.execute("SELECT start,end,0 AS metadata_verified FROM sync_runs WHERE provider=? AND account=? "
                                 "AND status='success' AND start<=? AND end>=? ORDER BY id",
                                 (provider,account,end,start)).fetchall()
        for interval in intervals:
            left=max(first,date.fromisoformat(interval["start"]))
            right=min(last,date.fromisoformat(interval["end"]))
            days={left+timedelta(days=n) for n in range((right-left).days+1)}
            covered.update(days)
            # The latest successful replacement for each date determines its
            # provenance, even if an older verified snapshot once covered it.
            if interval["metadata_verified"]:
                verified.update(days)
            else:
                verified.difference_update(days)
        latest=db.execute("SELECT status,finished_at FROM sync_runs WHERE provider=? AND account=? AND start<=? AND end>=? ORDER BY id DESC LIMIT 1",
                          (provider,account,end,start)).fetchone()
        account_run=db.execute("SELECT start,end,status,finished_at FROM sync_runs WHERE provider=? AND account=? ORDER BY id DESC LIMIT 1",
                               (provider,account)).fetchone()
        metadata=last_successful_metadata(db,provider,account)
        for row in db.execute("SELECT currency,spend_micros FROM spend WHERE provider=? AND account=? AND day BETWEEN ? AND ?",
                              (provider,account,start,end)):
            amounts[row["currency"]]+=row["spend_micros"]
            counts[row["currency"]]+=1
    requested=(last-first).days+1
    return {"provider":provider,"start":start,"end":end,"days_requested":requested,
            "days_covered_by_successful_fetch":len(covered),"coverage_complete":len(covered)==requested,
            "days_covered_by_metadata_verified_fetch":len(verified),"metadata_verified_coverage_complete":len(verified)==requested,
            "latest_overlapping_run":run_dict(latest),
            "latest_account_run":run_dict(account_run),
            "last_successful_account_metadata":metadata,
            "spend_by_currency":[{"currency":c,"spend":format(Decimal(amounts[c])/Decimal(1000000),"f"),
                                  "daily_campaign_rows":counts[c]} for c in sorted(amounts)],
            "note":"A successful fetch may be empty. Coverage_complete measures fetch dates, not independent metadata verification: check metadata_verified_coverage_complete separately (older snapshots remain unverified until refreshed). Missing coverage or a failed/latest running sync means results may be incomplete or stale. If latest account run has no range, metadata/date verification did not complete. Null last-successful metadata means no independently verified snapshot for this account. Spend is not revenue or CAC."}


def create_server(path,provider,account):
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations
    server=FastMCP("Marketing Data QA (read-only)",instructions="Query cached, account-scoped advertising spend. No live provider calls and no write tools.")
    annotations=ToolAnnotations(readOnlyHint=True,destructiveHint=False,idempotentHint=True,openWorldHint=False)

    @server.tool(annotations=annotations)
    def sync_health() -> dict:
        """Check whether the most recent synchronization succeeded and when."""
        return health(path,provider,account)

    @server.tool(annotations=annotations)
    def spend_summary(start: str,end: str) -> dict:
        """Get cached daily advertising spend by currency, with date coverage and latest sync status."""
        return summary(path,provider,account,start,end)

    return server


def main():
    parser=argparse.ArgumentParser(description="Account-scoped, read-only STDIO MCP server")
    parser.add_argument("--db",type=Path,required=True)
    parser.add_argument("--provider",choices=("google_ads","demo"),required=True)
    parser.add_argument("--account",required=True)
    args=parser.parse_args()
    account=account_id(args.account)
    # Check DB availability before starting stdio protocol.
    with closing(read_db(args.db)) as db:
        db.execute("SELECT 1 FROM sync_runs LIMIT 1")
    create_server(args.db,args.provider,account).run(transport="stdio")


if __name__ == "__main__":
    main()
