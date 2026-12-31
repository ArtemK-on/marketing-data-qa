"""Experimental single-account Google Ads spend sync; no ChatGPT dependency."""
import argparse
import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, HTTPRedirectHandler, build_opener
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_RESPONSE = 32 * 1024 * 1024
MAX_PAGES = 1000
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
ACCOUNT_PATTERN = re.compile(r"[0-9]{10}\Z")
CAMPAIGN_PATTERN = re.compile(r"[0-9]{1,20}\Z")


class SyncError(Exception):
    """A sanitized, non-secret-bearing error suitable for operational logs."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(url, data, headers):
    """Fixed provider URLs only. Do not log raw responses or tokens."""
    opener = build_opener(NoRedirect())
    for attempt in range(3):
        request = Request(url, data=data, headers=headers, method="POST")
        try:
            with opener.open(request, timeout=30) as response:
                body = response.read(MAX_RESPONSE + 1)
                if len(body) > MAX_RESPONSE:
                    raise SyncError("Provider response exceeded size limit")
                return json.loads(body)
        except HTTPError as exc:
            code = exc.code
            exc.close()
            if code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise SyncError(f"Provider request failed (HTTP {code})") from None
        except (URLError, TimeoutError, OSError):
            if attempt == 2:
                raise SyncError("Provider connection failed") from None
        except (ValueError, UnicodeError):
            raise SyncError("Provider returned invalid JSON") from None
        time.sleep(2 ** attempt)
    raise SyncError("Provider request failed")


def account_id(value):
    value = value.replace("-", "")
    if not ACCOUNT_PATTERN.fullmatch(value):
        raise SyncError("Google Ads account ID must contain ten digits")
    return value


@dataclass(frozen=True)
class SpendRow:
    day: str
    campaign_id: str
    campaign_name: str
    currency: str
    timezone: str
    spend_micros: int


def parse_rows(response, start, end):
    if not isinstance(response, dict) or "error" in response:
        raise SyncError("Unexpected Google Ads response")
    rows = response.get("results", [])
    if not isinstance(rows, list):
        raise SyncError("Invalid result rows")
    for raw in rows:
        try:
            campaign = raw["campaign"]
            customer = raw["customer"]
            day = raw["segments"]["date"]
            ident = str(campaign["id"])
            name = campaign.get("name", "")
            currency = customer["currencyCode"]
            zone = customer["timeZone"]
            # Protobuf JSON may omit default zero-valued scalar fields.
            cost = raw.get("metrics", {}).get("costMicros", "0")
            if (not isinstance(day, str) or not DATE_PATTERN.fullmatch(day)
                    or not start <= date.fromisoformat(day) <= end
                    or not CAMPAIGN_PATTERN.fullmatch(ident)
                    or not isinstance(name, str)
                    or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
                    or not isinstance(zone, str) or not zone
                    or type(cost) not in (str, int) or not re.fullmatch(r"[0-9]+", str(cost))):
                raise ValueError()
            micros = int(cost)
            if micros > 2**63-1:
                raise ValueError()
        except (KeyError, ValueError, TypeError, AttributeError):
            raise SyncError("Malformed Google Ads spend row; snapshot not replaced") from None
        yield SpendRow(day, ident, name, currency, zone, micros)


class GoogleAdsConnector:
    """Direct Google Ads v25 REST read requests, with OAuth refresh."""

    def __init__(self, account, manager=None, transport=request_json):
        self.account = account_id(account)
        self.manager = account_id(manager) if manager else None
        self.transport = transport

    def fetch(self, start, end):
        if start > end or (end-start).days > 90:
            raise SyncError("Use a date range of at most 91 days")
        names = ["GOOGLE_ADS_CLIENT_ID", "GOOGLE_ADS_CLIENT_SECRET", "GOOGLE_ADS_REFRESH_TOKEN"]
        if any(not os.environ.get(name) for name in names):
            raise SyncError("Google OAuth credentials are not configured")
        payload = urlencode({"client_id": os.environ[names[0]], "client_secret": os.environ[names[1]],
                             "refresh_token": os.environ[names[2]], "grant_type": "refresh_token"}).encode()
        auth = self.transport(GOOGLE_TOKEN_URL, payload, {"Content-Type":"application/x-www-form-urlencoded"})
        if not isinstance(auth, dict) or not isinstance(auth.get("access_token"), str) or not auth["access_token"]:
            raise SyncError("Google OAuth refresh did not return a token")
        headers = {"Content-Type":"application/json", "Authorization":"Bearer " + auth["access_token"]}
        if self.manager:
            headers["login-customer-id"] = self.manager
        # Google Cloud project access controls production access (v25+).
        url = f"https://googleads.googleapis.com/v25/customers/{self.account}/googleAds:search"
        query = ("SELECT customer.currency_code, customer.time_zone, campaign.id, campaign.name, "
                 "segments.date, metrics.cost_micros FROM campaign "
                 f"WHERE segments.date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}'")
        token = None
        seen = set()
        for _ in range(MAX_PAGES):
            body = {"query": query}
            if token:
                body["pageToken"] = token
            response = self.transport(url, json.dumps(body).encode(), headers)
            yield from parse_rows(response, start, end)
            token = response.get("nextPageToken")
            if not token:
                return
            if not isinstance(token, str) or token in seen:
                raise SyncError("Invalid or repeated Google Ads pagination token")
            seen.add(token)
        raise SyncError("Google Ads pagination limit reached; snapshot not replaced")


class DemoConnector:
    """A safe fixture for smoke tests and onboarding (not an external connection)."""
    account = "0000000000"

    def fetch(self, start, end):
        for day in (start, end) if start != end else (start,):
            yield SpendRow(day.isoformat(), "101", "Synthetic campaign", "USD", "UTC", 12500000)


def connect_db(path):
    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS spend (
        provider TEXT NOT NULL, account TEXT NOT NULL, day TEXT NOT NULL,
        campaign_id TEXT NOT NULL, campaign_name TEXT NOT NULL,
        currency TEXT NOT NULL, timezone TEXT NOT NULL, spend_micros INTEGER NOT NULL,
        PRIMARY KEY(provider,account,day,campaign_id)
    );
    CREATE TABLE IF NOT EXISTS sync_runs (
        id INTEGER PRIMARY KEY, provider TEXT NOT NULL, account TEXT NOT NULL,
        start TEXT NOT NULL, end TEXT NOT NULL, started_at TEXT NOT NULL,
        finished_at TEXT, status TEXT NOT NULL, rows INTEGER, note TEXT
    );
    """)
    return db


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def sync_once(db, provider, connector, start, end):
    # Context-managed transaction protects prior results on partial failures.
    if start > end or (end-start).days > 90:
        raise SyncError("Use a date range of at most 91 days")
    account = connector.account
    with db:
        run = db.execute(
            "INSERT INTO sync_runs(provider,account,start,end,started_at,status) VALUES(?,?,?,?,?,?)",
            (provider, account, str(start), str(end), utc_now(), "running")
        ).lastrowid
    try:
        rows = list(connector.fetch(start, end))
        keys = {(row.day, row.campaign_id) for row in rows}
        if len(keys) != len(rows):
            raise SyncError("Duplicate daily campaign rows; snapshot not replaced")
        if any(not str(start) <= row.day <= str(end) for row in rows):
            raise SyncError("Provider returned dates outside requested range")
        if len({(row.currency,row.timezone) for row in rows}) > 1:
            raise SyncError("Mixed account currency or timezone; snapshot not replaced")
        with db:
            db.execute("DELETE FROM spend WHERE provider=? AND account=? AND day BETWEEN ? AND ?",
                       (provider, account, str(start), str(end)))
            db.executemany("INSERT INTO spend VALUES(?,?,?,?,?,?,?,?)",
                           [(provider,account,r.day,r.campaign_id,r.campaign_name,r.currency,r.timezone,r.spend_micros) for r in rows])
            db.execute("UPDATE sync_runs SET status='success',finished_at=?,rows=? WHERE id=?",
                       (utc_now(),len(rows),run))
        return len(rows)
    except (SyncError, sqlite3.Error):
        with db:
            db.execute("UPDATE sync_runs SET status='failed',finished_at=?,note=? WHERE id=?",
                       (utc_now(),"sync failed; previous snapshot preserved",run))
        raise


def export_ads(db, provider, account, output):
    """Generate the existing auditor's contract using a stable campaign key.
    Name-based CRM matching is not automatic and must not be inferred.
    """
    path = Path(output)
    rows = db.execute("SELECT day,campaign_id,currency,spend_micros FROM spend WHERE provider=? AND account=? ORDER BY day,campaign_id",
                      (provider,account)).fetchall()
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent, delete=False) as file:
            temp = Path(file.name)
            writer = csv.writer(file)
            writer.writerow(("date","channel","campaign","currency","spend"))
            for day,campaign,currency,micros in rows:
                writer.writerow((day,provider,f"{provider}:{account}:{campaign}",currency,
                                 format(Decimal(micros)/Decimal(1000000),"f")))
        os.replace(temp,path)
    finally:
        if temp and temp.exists():
            temp.unlink()


def period(args):
    if args.start is not None or args.end is not None:
        if not args.start or not args.end:
            raise SyncError("Provide both --start and --end")
        return date.fromisoformat(args.start), date.fromisoformat(args.end)
    if not 1 <= args.lookback_days <= 91:
        raise SyncError("Lookback must be 1–91 days")
    end = datetime.now(ZoneInfo(args.timezone)).date() - timedelta(days=1)
    return end - timedelta(days=args.lookback_days-1), end


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only scheduled spend sync (experimental single-account worker)")
    parser.add_argument("--db",type=Path,required=True,help="Private SQLite file outside the repo")
    parser.add_argument("--provider",choices=("google_ads","demo"),required=True)
    parser.add_argument("--account",help="Google Ads account ID")
    parser.add_argument("--manager",help="Optional manager account ID")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--timezone",default="UTC",help="Account reporting timezone for rolling date range")
    parser.add_argument("--lookback-days",type=int,default=7)
    parser.add_argument("--export",type=Path,help="Optional CSV snapshot for offline audit")
    args = parser.parse_args(argv)
    try:
        if args.provider == "google_ads" and not args.account:
            raise SyncError("--account is required for Google Ads")
        if args.provider == "demo" and (args.account or args.manager):
            raise SyncError("Demo uses synthetic data and no advertiser credentials")
        connector = DemoConnector() if args.provider == "demo" else GoogleAdsConnector(args.account,args.manager)
        start,end = period(args)
        db = connect_db(args.db)
        try:
            total = sync_once(db,args.provider,connector,start,end)
            if args.export:
                export_ads(db,args.provider,connector.account,args.export)
        finally:
            db.close()
        print(f"Sync completed: {total} daily campaign rows ({args.provider})")
        return 0
    except (SyncError, ValueError, ZoneInfoNotFoundError, sqlite3.Error, OSError) as exc:
        # Only explicitly sanitized error messages may be printed; paths and raw
        # provider payloads are not included.
        print(str(exc) if isinstance(exc, SyncError) else "Sync failed: check dates, database or output path.",file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
