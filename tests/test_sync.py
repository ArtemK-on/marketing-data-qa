import csv
import io
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from marketing_data_qa.sync import (
    DemoConnector, GoogleAdsConnector, SyncError, connect_db, sync_once, export_ads, SpendRow, main,
)
from marketing_data_qa.mcp_server import health, summary
START, END = date(2026, 11, 1), date(2026, 11, 2)
ACCOUNT = "1111111111"
GOOGLE_ENV = {"GOOGLE_ADS_CLIENT_ID":"synthetic", "GOOGLE_ADS_CLIENT_SECRET":"example", "GOOGLE_ADS_REFRESH_TOKEN":"example"}

def row(day="2026-11-01", cost="1250000", campaign="12", currency="USD", zone="UTC", account=ACCOUNT):
    return {"customer":{"id":account,"currencyCode":currency,"timeZone":zone},
            "campaign":{"id":campaign,"name":"Test"},"segments":{"date":day},"metrics":{"costMicros":cost}}


def metadata(zone="UTC", currency="USD", account=ACCOUNT):
    return {"results":[{"customer":{"id":account,"currencyCode":currency,"timeZone":zone}}]}


class FakeGoogle:
    def __init__(self, customer=None, pages=None):
        self.customer = metadata() if customer is None else customer
        self.pages = [{}] if pages is None else pages
        self.calls = []
        self.queries = []
        self.page = 0

    def __call__(self, url, data, headers):
        self.calls.append((url,data,headers))
        if url.endswith("/token"):
            self.page = 0
            return {"access_token":"synthetic"}
        body = json.loads(data)
        self.queries.append(body)
        if body["query"].endswith("FROM customer"):
            return self.customer
        page = self.pages[self.page]
        self.page += 1
        if isinstance(page, Exception):
            raise page
        return page


class TestSync(unittest.TestCase):
    def setUp(self):
        self.db = connect_db(":memory:")
    def tearDown(self):
        self.db.close()
    def test_sync_idempotent_and_export(self):
        for _ in range(2):
            self.assertEqual(sync_once(self.db,"demo",DemoConnector(),START,END),2)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM spend").fetchone()[0],2)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sync_runs WHERE status='success'").fetchone()[0],2)
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)/"ads.csv"
            export_ads(self.db,"demo","0000000000",output)
            result=list(csv.DictReader(io.StringIO(output.read_text())))
            self.assertEqual(len(result),2)
            self.assertEqual(result[0]["spend"],"12.5")
            self.assertEqual(result[0]["campaign"],"demo:0000000000:101")
    def test_partial_error_cannot_replace_snapshot(self):
        sync_once(self.db,"demo",DemoConnector(),START,END)
        class Partial(DemoConnector):
            def fetch(self,*_):
                yield SpendRow("2026-11-01","101","changed","USD","UTC",1)
                raise SyncError("page failed")
        with self.assertRaises(SyncError):
            sync_once(self.db,"demo",Partial(),START,END)
        self.assertEqual(self.db.execute("SELECT SUM(spend_micros) FROM spend").fetchone()[0],25000000)
        self.assertEqual(self.db.execute("SELECT status FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()[0],"failed")
    def test_provider_and_account_isolation(self):
        sync_once(self.db,"demo",DemoConnector(),START,END)
        sync_once(self.db,"other",DemoConnector(),START,END)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM spend").fetchone()[0],4)
    @patch.dict(os.environ,GOOGLE_ENV,clear=True)
    def test_google_pagination_and_normalization(self):
        fake = FakeGoogle(pages=[{"results":[row()],"nextPageToken":"next"},
                                 {"results":[row("2026-11-02", "2500000")]}])
        connector=GoogleAdsConnector("111-111-1111","222-222-2222",fake)
        self.assertEqual(sync_once(self.db,"google_ads",connector,START,END),2)
        self.assertEqual(self.db.execute("SELECT SUM(spend_micros) FROM spend").fetchone()[0],3750000)
        self.assertEqual(fake.queries[2]["pageToken"],"next")
        self.assertEqual(fake.calls[1][2]["login-customer-id"],"2222222222")
        self.assertTrue(fake.calls[1][0].endswith("/1111111111/googleAds:search"))
        self.assertEqual(fake.queries[0]["query"],"SELECT customer.id, customer.currency_code, customer.time_zone FROM customer")
        self.assertIn("metrics.cost_micros",fake.queries[1]["query"])
        self.assertIn("customer.id",fake.queries[1]["query"])
        self.assertEqual(self.db.execute("SELECT account,currency,timezone FROM account_metadata").fetchone(),(ACCOUNT,"USD","UTC"))
    @patch.dict(os.environ,{},clear=True)
    def test_no_credentials_never_contacts_api(self):
        def no_network(*_):
            self.fail("Unexpected network request")
        with self.assertRaises(SyncError):
            sync_once(self.db,"google_ads",GoogleAdsConnector("1111111111",transport=no_network),START,END)
    @patch.dict(os.environ,GOOGLE_ENV,clear=True)
    def test_repeating_page_token_rejected(self):
        fake=FakeGoogle(pages=[{"results":[row()],"nextPageToken":"same"}]*2)
        with self.assertRaises(SyncError):
            sync_once(self.db,"google_ads",GoogleAdsConnector("1111111111",transport=fake),START,END)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM spend").fetchone()[0],0)
    def test_duplicate_rows_rejected(self):
        class Duplicate(DemoConnector):
            def fetch(self,*_):
                yield SpendRow(str(START),"1","a","USD","UTC",10)
                yield SpendRow(str(START),"1","a","USD","UTC",10)
        with self.assertRaises(SyncError):
            sync_once(self.db,"demo",Duplicate(),START,END)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM spend").fetchone()[0],0)

    @patch.dict(os.environ,GOOGLE_ENV,clear=True)
    def test_rolling_at_utc_boundary_uses_account_zone_even_on_empty_report(self):
        instant=datetime(2026,11,2,0,30,tzinfo=timezone.utc)
        for account,zone,start,end in (
            (ACCOUNT,"America/Los_Angeles","2026-10-30","2026-10-31"),
            ("2222222222","UTC","2026-10-31","2026-11-01"),
        ):
            with self.subTest(zone=zone):
                fake=FakeGoogle(metadata(zone=zone,account=account),pages=[{}])
                n=sync_once(self.db,"google_ads",GoogleAdsConnector(account,transport=fake),lookback_days=2,now=instant)
                self.assertEqual(n,0)
                self.assertIn(f"BETWEEN '{start}' AND '{end}'", fake.queries[1]["query"])
                self.assertEqual(self.db.execute("SELECT start,end,status,rows FROM sync_runs WHERE account=?",(account,)).fetchone(),(start,end,"success",0))
                self.assertEqual(self.db.execute("SELECT currency,timezone FROM account_metadata WHERE account=?",(account,)).fetchone(),("USD",zone))

    @patch.dict(os.environ,GOOGLE_ENV,clear=True)
    def test_rolling_east_of_utc_excludes_actual_current_day(self):
        fake=FakeGoogle(metadata("Asia/Tashkent"),pages=[{}])
        instant=datetime(2026,11,2,23,0,tzinfo=timezone.utc)
        sync_once(self.db,"google_ads",GoogleAdsConnector(ACCOUNT,transport=fake),lookback_days=1,now=instant)
        self.assertIn("BETWEEN '2026-11-02' AND '2026-11-02'", fake.queries[1]["query"])

    @patch.dict(os.environ,GOOGLE_ENV,clear=True)
    def test_wrong_explicit_timezone_rejected_before_spend_even_historical(self):
        for dates in ((START,END), (None,None)):
            fake=FakeGoogle(metadata("Asia/Tashkent"),pages=[{}])
            with self.assertRaisesRegex(SyncError,"Configured timezone"):
                sync_once(self.db,"google_ads",GoogleAdsConnector(ACCOUNT,transport=fake),*dates,expected_timezone="UTC")
            self.assertEqual(len(fake.queries),1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM account_metadata").fetchone()[0],0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sync_runs WHERE status='failed'").fetchone()[0],2)

    @patch.dict(os.environ,GOOGLE_ENV,clear=True)
    def test_malformed_metadata_does_not_fetch_or_persist(self):
        for wrong in ({}, {"results":[]}, {"results":[{},{}]}, metadata(account="2222222222"),
                      metadata(zone="Not/A_Zone"), metadata(currency="usd"),
                      {"results":[{"customer":{"id":ACCOUNT,"currencyCode":"USD"}}]},
                      dict(metadata(),nextPageToken="unexpected")):
            with self.subTest(metadata=wrong):
                fake=FakeGoogle(wrong)
                with self.assertRaises(SyncError):
                    sync_once(self.db,"google_ads",GoogleAdsConnector(ACCOUNT,transport=fake),START,END)
                self.assertEqual(len(fake.queries),1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM account_metadata").fetchone()[0],0)

    @patch.dict(os.environ,GOOGLE_ENV,clear=True)
    def test_rows_wrong_or_mixed_metadata_preserve_previous_snapshot(self):
        connector=GoogleAdsConnector(ACCOUNT,transport=FakeGoogle(pages=[{"results":[row()]}]))
        sync_once(self.db,"google_ads",connector,START,END)
        previous=self.db.execute("SELECT * FROM account_metadata").fetchone()
        for bad in (row(zone="Asia/Tashkent"),row(currency="EUR"),row(account="2222222222")):
            with self.subTest(row=bad):
                # Single consistently wrong row and a mismatch on a later page.
                for pages in ([{"results":[bad]}],
                              [{"results":[row()],"nextPageToken":"next"},{"results":[bad]}]):
                    with self.assertRaisesRegex(SyncError,"does not match verified"):
                        sync_once(self.db,"google_ads",GoogleAdsConnector(ACCOUNT,transport=FakeGoogle(pages=pages)),START,END)
                    self.assertEqual(self.db.execute("SELECT * FROM account_metadata").fetchone(),previous)
                    self.assertEqual(self.db.execute("SELECT SUM(spend_micros) FROM spend").fetchone()[0],1250000)
                    self.assertEqual(self.db.execute("SELECT status FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()[0],"failed")

    @patch.dict(os.environ,GOOGLE_ENV,clear=True)
    def test_repeat_empty_and_failed_sync_never_invent_or_lose_metadata(self):
        fake=FakeGoogle(pages=[{"results":[row()]}])
        connector=GoogleAdsConnector(ACCOUNT,transport=fake)
        sync_once(self.db,"google_ads",connector,START,END)
        before=self.db.execute("SELECT * FROM account_metadata").fetchone()
        fake.pages=[{"results":[row()],"nextPageToken":"next"},SyncError("page failed")]
        with self.assertRaises(SyncError):
            sync_once(self.db,"google_ads",connector,START,END)
        self.assertEqual(self.db.execute("SELECT * FROM account_metadata").fetchone(),before)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM spend").fetchone()[0],1)
        fake.pages=[{}]
        self.assertEqual(sync_once(self.db,"google_ads",connector,START,END),0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM spend").fetchone()[0],0)
        after=self.db.execute("SELECT * FROM account_metadata").fetchone()
        self.assertGreater(after[-1],before[-1])
        # Changed timezone/currency in fresh metadata cannot rewrite even an empty prior snapshot.
        fake.customer=metadata("Asia/Tashkent")
        with self.assertRaisesRegex(SyncError,"Stored account metadata differs"):
            sync_once(self.db,"google_ads",connector,START,END)
        self.assertEqual(self.db.execute("SELECT * FROM account_metadata").fetchone(),after)
        self.assertEqual(sum(q["query"].endswith("FROM customer") for q in fake.queries),4)
        self.assertEqual(self.db.execute("SELECT status FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()[0],"failed")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sync_run_metadata").fetchone()[0],2)

    @patch.dict(os.environ,GOOGLE_ENV,clear=True)
    def test_fresh_metadata_change_preserves_nonempty_previous_snapshot(self):
        fake=FakeGoogle(pages=[{"results":[row()]}])
        connector=GoogleAdsConnector(ACCOUNT,transport=fake)
        sync_once(self.db,"google_ads",connector,START,END)
        before=self.db.execute("SELECT * FROM account_metadata").fetchone()
        spend=self.db.execute("SELECT * FROM spend").fetchall()
        fake.customer=metadata("Asia/Tashkent")
        fake.pages=[{"results":[row(zone="Asia/Tashkent",cost="1")]}]
        with self.assertRaisesRegex(SyncError,"Stored account metadata differs"):
            sync_once(self.db,"google_ads",connector,START,END)
        self.assertEqual(self.db.execute("SELECT * FROM account_metadata").fetchone(),before)
        self.assertEqual(self.db.execute("SELECT * FROM spend").fetchall(),spend)
        self.assertEqual(self.db.execute("SELECT status,note FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone(),
                         ("failed","sync failed; previous snapshot preserved"))

    @patch.dict(os.environ,GOOGLE_ENV,clear=True)
    def test_legacy_mismatch_is_not_silently_erased(self):
        self.db.execute("INSERT INTO spend VALUES(?,?,?,?,?,?,?,?)",("google_ads",ACCOUNT,str(START),"1","old","EUR","UTC",100))
        self.db.commit()
        fake=FakeGoogle(pages=[{}])
        with self.assertRaisesRegex(SyncError,"Stored account metadata differs"):
            sync_once(self.db,"google_ads",GoogleAdsConnector(ACCOUNT,transport=fake),START,END)
        self.assertEqual(self.db.execute("SELECT SUM(spend_micros) FROM spend").fetchone()[0],100)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM account_metadata").fetchone()[0],0)

    @patch.dict(os.environ,GOOGLE_ENV,clear=True)
    def test_cli_rolling_and_mcp_expose_last_successful_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"sync.sqlite"
            fake=FakeGoogle(metadata("Asia/Tashkent"))
            with patch("marketing_data_qa.sync.GoogleAdsConnector",return_value=GoogleAdsConnector(ACCOUNT,transport=fake)):
                self.assertEqual(main(["--provider","google_ads","--account",ACCOUNT,"--db",str(path),"--lookback-days","1"]),0)
                self.assertEqual(main(["--provider","google_ads","--account",ACCOUNT,"--db",str(path),"--timezone","UTC"]),1)
            h=health(path,"google_ads",ACCOUNT)
            self.assertEqual(h["latest_run"]["status"],"failed")
            self.assertIsNone(h["latest_run"]["start"])
            self.assertEqual(h["last_successful_account_metadata"]["timezone"],"Asia/Tashkent")
            self.assertEqual(summary(path,"google_ads",ACCOUNT,str(START),str(END))["latest_account_run"]["status"],"failed")

    def test_legacy_mcp_coverage_stays_unverified_until_each_day_refetched(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"legacy.sqlite"
            db=connect_db(path)
            sync_once(db,"demo",DemoConnector(),START,END)
            # Simulate an unmodified v0.3 database with spend/coverage but no
            # independent metadata, including no new schema tables at all.
            db.execute("DROP TABLE sync_run_metadata")
            db.execute("DROP TABLE account_metadata")
            db.close()
            self.assertIsNone(health(path,"demo",DemoConnector.account)["last_successful_account_metadata"])
            result=summary(path,"demo",DemoConnector.account,str(START),str(END))
            self.assertTrue(result["coverage_complete"])
            self.assertFalse(result["metadata_verified_coverage_complete"])
            self.assertEqual(result["days_covered_by_metadata_verified_fetch"],0)
            db=connect_db(path)
            sync_once(db,"demo",DemoConnector(),START,START)
            db.close()
            self.assertIsNotNone(health(path,"demo",DemoConnector.account)["last_successful_account_metadata"])
            result=summary(path,"demo",DemoConnector.account,str(START),str(END))
            self.assertEqual(result["days_covered_by_metadata_verified_fetch"],1)
            self.assertFalse(result["metadata_verified_coverage_complete"])
            db=connect_db(path)
            sync_once(db,"demo",DemoConnector(),END,END)
            db.close()
            self.assertTrue(summary(path,"demo",DemoConnector.account,str(START),str(END))["metadata_verified_coverage_complete"])
