import csv
import io
from datetime import date
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from marketing_data_qa.sync import (
    DemoConnector, GoogleAdsConnector, SyncError, connect_db, sync_once, export_ads, SpendRow,
)
START, END = date(2026, 11, 1), date(2026, 11, 2)

def row(day="2026-11-01", cost="1250000", campaign="12", currency="USD"):
    return {"customer":{"currencyCode":currency,"timeZone":"UTC"},
            "campaign":{"id":campaign,"name":"Test"},"segments":{"date":day},"metrics":{"costMicros":cost}}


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
        class Partial:
            account="0000000000"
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
    @patch.dict(os.environ,{"GOOGLE_ADS_CLIENT_ID":"synthetic","GOOGLE_ADS_CLIENT_SECRET":"example","GOOGLE_ADS_REFRESH_TOKEN":"example"},clear=True)
    def test_google_pagination_and_normalization(self):
        calls=[]
        def fake(url,data,headers):
            calls.append((url,data,headers))
            if len(calls)==1:
                return {"access_token":"synthetic"}
            if len(calls)==2:
                return {"results":[row()],"nextPageToken":"next"}
            return {"results":[row("2026-11-02", "2500000")]}
        connector=GoogleAdsConnector("111-111-1111","222-222-2222",fake)
        self.assertEqual(sync_once(self.db,"google_ads",connector,START,END),2)
        self.assertEqual(self.db.execute("SELECT SUM(spend_micros) FROM spend").fetchone()[0],3750000)
        self.assertEqual(json.loads(calls[2][1])["pageToken"],"next")
        self.assertEqual(calls[1][2]["login-customer-id"],"2222222222")
        self.assertTrue(calls[1][0].endswith("/1111111111/googleAds:search"))
        self.assertIn("metrics.cost_micros",json.loads(calls[1][1])["query"])
    @patch.dict(os.environ,{},clear=True)
    def test_no_credentials_never_contacts_api(self):
        def no_network(*_):
            self.fail("Unexpected network request")
        with self.assertRaises(SyncError):
            sync_once(self.db,"google_ads",GoogleAdsConnector("1111111111",transport=no_network),START,END)
    @patch.dict(os.environ,{"GOOGLE_ADS_CLIENT_ID":"synthetic","GOOGLE_ADS_CLIENT_SECRET":"example","GOOGLE_ADS_REFRESH_TOKEN":"example"},clear=True)
    def test_repeating_page_token_rejected(self):
        def fake(url,*_):
            if url.endswith("/token"): return {"access_token":"synthetic"}
            return {"results":[row()],"nextPageToken":"same"}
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
