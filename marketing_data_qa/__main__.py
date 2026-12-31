import argparse
import csv
import json
from html import escape
import sys
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from contextlib import nullcontext
from . import __version__

ADS = ("date", "channel", "campaign", "currency", "spend")
LEADS = ("lead_id", "customer_id", "created_at", "channel", "campaign", "currency")
PAYMENTS = ("payment_id", "lead_id", "paid_at", "currency", "amount")

def ratio(a,b):
    return str((a/b).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) if b else None

def load(path, cols, keys, date_col, amount_col, source, flag):
    records, excluded = {}, set()
    with (nullcontext(path) if hasattr(path, "read") else open(path, encoding="utf-8-sig", newline="")) as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames) or not set(cols).issubset(reader.fieldnames):
            raise ValueError(f"{source}: expected headers {', '.join(cols)}")
        for line,row in enumerate(reader,2):
            try:
                if None in row or any(row.get(c) is None for c in cols):
                    raise ValueError()
                r = {c:row[c].strip() for c in cols}
                if not all(r.values()):
                    raise ValueError()
                for c in ("channel","campaign"):
                    if c in r: r[c] = r[c].casefold()
                r["currency"] = r["currency"].upper()
                if len(r["currency"]) != 3 or not r["currency"].isascii() or not r["currency"].isalpha():
                    raise ValueError()
                r[date_col] = date.fromisoformat(r[date_col])
                if amount_col:
                    r[amount_col] = Decimal(r[amount_col])
                    if not r[amount_col].is_finite() or r[amount_col] < 0:
                        raise ValueError()
            except (ValueError, InvalidOperation):
                flag("invalid_row", source, "error", line)
                continue
            k = tuple(r[c] for c in keys)
            if k in excluded:
                flag("conflicting_duplicate",source,"error",line)
            elif k in records and records[k] != r:
                records.pop(k); excluded.add(k)
                flag("conflicting_duplicate",source,"error",line)
            elif k in records:
                flag("exact_duplicate",source,"warning",line)
            else:
                records[k] = r
    return list(records.values())

def audit(ads_path, leads_path, payments_path, start, end, as_of, window=30):
    if not start <= end <= as_of or not 0 <= window <= 3650:
        raise ValueError("Require start <= end <= as-of; window days 0–3650.")
    issues = []
    def flag(code,source,severity="warning",line=None):
        item=dict(code=code,source=source,severity=severity)
        if line is not None: item["line"]=line
        issues.append(item)
    ads=load(ads_path,ADS,("date","channel","campaign","currency"),"date","spend","ads",flag)
    leads=load(leads_path,LEADS,("lead_id",),"created_at",None,"leads",flag)
    payments=load(payments_path,PAYMENTS,("payment_id",),"paid_at","amount","payments",flag)
    def key(r): return (r["channel"],r["campaign"],r["currency"])
    groups=defaultdict(lambda:dict(spend=Decimal(0),leads=0,paid=set(),revenue=Decimal(0),new=set()))
    ad_keys=set()
    for a in ads:
        if start <= a["date"] <= end:
            k=key(a); ad_keys.add(k); groups[k]["spend"]+=a["spend"]
    index={l["lead_id"]:l for l in leads}
    for l in leads:
        if start <= l["created_at"] <= end:
            k=key(l); groups[k]["leads"]+=1
            if k not in ad_keys: flag("unmatched_attribution","leads")
    if not groups:
        flag("no_cohort_data", "period", "error")
    first, ambiguous, cohort = {},set(),[]
    for p in sorted(payments,key=lambda r:(r["paid_at"],r["payment_id"])):
        if p["paid_at"] > as_of:
            flag("future_payment","payments"); continue
        l=index.get(p["lead_id"])
        if l is None:
            flag("orphan_payment","payments","error"); continue
        if p["paid_at"] < l["created_at"] or p["currency"] != l["currency"]:
            flag("date_or_currency_mismatch","payments","error"); continue
        if p["amount"] == 0:
            flag("zero_payment","payments"); continue
        c=l["customer_id"]
        stamp=(p["paid_at"],l["lead_id"])
        if c not in first: first[c]=stamp
        elif stamp[0]==first[c][0] and stamp[1]!=first[c][1]: ambiguous.add(c)
        if start <= l["created_at"] <= end and (p["paid_at"]-l["created_at"]).days <= window:
            cohort.append((p,l))
    for _ in ambiguous: flag("ambiguous_first_payment","payments","error")
    for p,l in cohort:
        g=groups[key(l)]; g["revenue"]+=p["amount"]; g["paid"].add(l["lead_id"])
        c=l["customer_id"]
        if c not in ambiguous and first[c]==(p["paid_at"],l["lead_id"]): g["new"].add(c)
    mature=(as_of-end).days>=window
    if not mature: flag("immature_cohort","period")
    rows=[]
    for (channel,campaign,currency),g in sorted(groups.items()):
        s,n,p,b,r=g["spend"],g["leads"],len(g["paid"]),len(g["new"]),g["revenue"]
        mapped=(channel,campaign,currency) in ad_keys
        rows.append(dict(channel=channel,campaign=campaign,currency=currency,spend=str(s),leads=n,paid_leads=p,
                         cohort_revenue=str(r),observed_new_payers=b,cpl=ratio(s,Decimal(n)) if mapped else None,
                         cost_per_paid_lead=ratio(s,Decimal(p)) if mapped else None,
                         observed_new_payer_cac=ratio(s,Decimal(b)) if mapped else None,cohort_roas=ratio(r,s)))
    return dict(period=dict(start=str(start),end=str(end),as_of=str(as_of),window_days=window,mature=mature),
                provisional=not mature or any(i["severity"]=="error" or i["code"]=="unmatched_attribution" for i in issues),
                assumptions=["Spend is aggregated once per date/channel/campaign/currency.",
                             "CAC counts first positive payments in supplied history only. Missing prior history biases new-customer counts.",
                             "Revenue is linked cohort payments, not calendar revenue or profit. Currencies are never summed.",
                             "Refunds and taxes are not modelled."],issues=issues,groups=rows)

def html_report(report):
    def cell(v): return escape("—" if v is None else str(v))
    cols = ["channel","campaign","currency","spend","leads","paid_leads","cohort_revenue","observed_new_payers","cpl","cost_per_paid_lead","observed_new_payer_cac","cohort_roas"]
    headers = "".join(f"<th>{cell(c.replace('_',' '))}</th>" for c in cols)
    body = "".join("<tr>"+"".join(f"<td>{cell(row[c])}</td>" for c in cols)+"</tr>" for row in report["groups"])
    issues = "".join(f"<li>{cell(i['severity'])}: {cell(i['code'])} ({cell(i['source'])}, line {cell(i.get('line'))})</li>" for i in report["issues"]) or "<li>No issues found.</li>"
    assumptions = "".join(f"<li>{cell(a)}</li>" for a in report["assumptions"])
    p = report["period"]
    state = "Provisional — investigate before using" if report["provisional"] else "No blocking issues detected"
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Marketing Data QA</title><style>
    *{{box-sizing:border-box}}body{{font:16px system-ui,sans-serif;background:#f5f7fa;color:#17223a;margin:0}}main{{max-width:1300px;margin:48px auto;padding:24px}}h1{{font-size:36px;letter-spacing:-1px;margin:0}}.label{{font-size:13px;text-transform:uppercase;letter-spacing:2px;color:#506a9d}}section{{background:white;border:1px solid #dce3ed;border-radius:16px;padding:24px;margin:24px 0;overflow:auto}}table{{border-collapse:collapse;width:100%;font-size:14px;min-width:850px}}th,td{{text-align:right;padding:12px;border-bottom:1px solid #e4eaf2}}th{{background:#edf2fa}}td:first-child,th:first-child,td:nth-child(2),th:nth-child(2){{text-align:left}}li{{margin:8px 0}}.state{{font-weight:650;color:#31549a}}footer{{color:#526580;font-size:13px}}
    </style></head><body><main><p class="label">Local-first · Cohort audit</p><h1>Marketing Data QA</h1><p>{cell(p['start'])} to {cell(p['end'])} · D{cell(p['window_days'])} · as of {cell(p['as_of'])}</p><p class="state">{cell(state)}</p><section><h2>Campaign metrics</h2><table><thead><tr>{headers}</tr></thead><tbody>{body}</tbody></table></section><section><h2>Data quality findings</h2><ul>{issues}</ul></section><section><h2>Assumptions and limits</h2><ul>{assumptions}</ul></section><footer>Offline report · No customer identifiers included · v{__version__}</footer></main></body></html>"""

def main(argv=None):
    p=argparse.ArgumentParser(description="Offline marketing export QA and cohort metrics")
    for arg in ("ads","leads","payments","start","end","as-of"): p.add_argument("--"+arg,required=True)
    p.add_argument("--window-days",type=int,default=30)
    p.add_argument("--output",type=Path)
    p.add_argument("--html",type=Path,help="Write an offline HTML report")
    a=p.parse_args(argv)
    try:
        report=audit(a.ads,a.leads,a.payments,date.fromisoformat(a.start),date.fromisoformat(a.end),date.fromisoformat(a.as_of),a.window_days)
        payload=json.dumps(report,ensure_ascii=False,indent=2)+"\n"
        if a.output: a.output.write_text(payload,encoding="utf-8")
        else: sys.stdout.write(payload)
        if a.html: a.html.write_text(html_report(report),encoding="utf-8")
    except (OSError,ValueError,csv.Error,InvalidOperation) as e:
        p.exit(2,f"Error: {e}\n")
    return 1 if any(i["severity"]=="error" for i in report["issues"]) else 0

if __name__=="__main__": raise SystemExit(main())
