import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path
from marketing_data_qa.__main__ import audit, ADS, LEADS, PAYMENTS

class Tests(unittest.TestCase):
    def run_data(self,ads,leads,payments,asof=date(2026,12,31),window=30):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)
            for name,headers,rows in [('ads',ADS,ads),('leads',LEADS,leads),('payments',PAYMENTS,payments)]:
                with (p/f'{name}.csv').open('w',newline='') as f:
                    w=csv.writer(f); w.writerow(headers); w.writerows(rows)
            return audit(p/'ads.csv',p/'leads.csv',p/'payments.csv',date(2026,11,1),date(2026,11,2),asof,window)
    def test_example(self):
        e=Path(__file__).resolve().parents[1]/'examples'
        r=audit(e/'ads.csv',e/'leads.csv',e/'payments.csv',date(2026,11,1),date(2026,11,2),date(2026,12,31))
        a,b=r['groups']
        self.assertEqual((a['spend'],a['cohort_revenue'],a['observed_new_payer_cac']),('200','350','200.00'))
        self.assertEqual((b['cohort_revenue'],b['cohort_roas'],b['observed_new_payer_cac']),('500','5.00','50.00'))
        self.assertEqual(r['issues'][0]['code'],'exact_duplicate')
        self.assertFalse(r['provisional'])
    def test_conflict_orphan(self):
        r=self.run_data([('2026-11-01','a','b','USD','20'),('2026-11-01','a','b','USD','30')],[('l','c','2026-11-01','a','b','USD')],[('p','missing','2026-11-02','USD','99')])
        self.assertEqual(r['groups'][0]['spend'],'0')
        self.assertTrue(r['provisional'])
        self.assertIsNone(r['groups'][0]['cpl'])
        self.assertTrue({'conflicting_duplicate','orphan_payment'}.issubset({i['code'] for i in r['issues']}))
    def test_repeat_customer_and_outside_window(self):
        r=self.run_data([('2026-11-01','a','b','USD','20')],[('old','c','2026-10-01','a','b','USD'),('new','c','2026-11-01','a','b','USD')],[('p1','old','2026-10-02','USD','100'),('p2','new','2026-11-02','USD','100'),('p3','new','2026-12-20','USD','999')])
        self.assertEqual(r['groups'][0]['cohort_revenue'],'100')
        self.assertEqual(r['groups'][0]['observed_new_payers'],0)
    def test_immature_future(self):
        r=self.run_data([('2026-11-01','a','b','USD','20')],[('l','c','2026-11-01','a','b','USD')],[('p','l','2026-11-10','USD','99')],date(2026,11,5))
        self.assertTrue(r['provisional']); self.assertEqual(r['groups'][0]['cohort_revenue'],'0')
    def test_currencies(self):
        r=self.run_data([('2026-11-01','a','b','USD','20'),('2026-11-01','a','b','RUB','500')],[('l','c','2026-11-01','a','b','USD')],[('p','l','2026-11-02','RUB','100')])
        self.assertEqual(len(r['groups']),2); self.assertTrue(r['provisional']); self.assertEqual(r['groups'][1]['cohort_revenue'],'0')
    def test_mature_window_changes_channel_ranking(self):
        ads=[("2026-11-01","search","a","USD","150"),("2026-11-01","social","b","USD","200")]
        leads=[("l1","c1","2026-11-01","search","a","USD"),("l2","c2","2026-11-01","social","b","USD"),("l3","c3","2026-11-01","social","b","USD")]
        payments=[("p1","l1","2026-11-05","USD","100"),("p1","l1","2026-11-05","USD","100"),("p2","l1","2026-11-05","USD","50"),("p3","l2","2026-11-05","USD","100"),("p4","l3","2026-12-01","USD","100")]
        d14=self.run_data(ads,leads,payments,date(2027,1,5),14)
        d60=self.run_data(ads,leads,payments,date(2027,1,5),60)
        self.assertEqual([r["observed_new_payer_cac"] for r in d14["groups"]],["150.00","200.00"])
        self.assertEqual([r["observed_new_payer_cac"] for r in d60["groups"]],["150.00","100.00"])
        self.assertEqual(d60["groups"][0]["cohort_revenue"],"150")
        self.assertEqual(d60["groups"][0]["observed_new_payers"],1)
    def test_empty_export_is_not_clean(self):
        r=self.run_data([],[],[])
        self.assertTrue(r["provisional"])
        self.assertEqual(r["groups"],[])
        self.assertIn("no_cohort_data",[i["code"] for i in r["issues"]])
    def test_no_payments_with_spend_and_leads(self):
        r=self.run_data([("2026-11-01","a","b","USD","20")],[("l","c","2026-11-01","a","b","USD")],[])
        self.assertFalse(r["provisional"])
        self.assertEqual(r["groups"][0]["paid_leads"],0)
        self.assertIsNone(r["groups"][0]["observed_new_payer_cac"])
    def test_ambiguous(self):
        r=self.run_data([('2026-11-01','a','b','USD','20')],[('l1','c','2026-11-01','a','b','USD'),('l2','c','2026-11-01','a','b','USD')],[('p1','l1','2026-11-02','USD','99'),('p2','l2','2026-11-02','USD','88')])
        self.assertEqual(r['groups'][0]['observed_new_payers'],0)
        self.assertIn('ambiguous_first_payment',[i['code'] for i in r['issues']])
if __name__=='__main__': unittest.main()
