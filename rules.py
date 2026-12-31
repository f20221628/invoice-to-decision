"""Step 2: plain Python checks. The model never decides; these rules do."""
import re, sqlite3, datetime as dt
from difflib import SequenceMatcher
from pathlib import Path
import pandas as pd

HERE = Path(__file__).parent
DATA = HERE / "data" / "procurement_data.xlsx"
LEDGER = HERE / "ledger.db"
PRICE_TOL, ROUNDING, TAX_RATE = 0.02, 10, 0.18
RANK = {"APPROVE": 0, "REVIEW": 1, "HOLD": 2, "REJECT": 3}

def load():
    return pd.read_excel(DATA, sheet_name=None)

def words(s): return re.sub(r"[^a-z0-9 ]", " ", str(s).lower()).split()
def similar(a, b): return SequenceMatcher(None, " ".join(words(a)), " ".join(words(b))).ratio()
def exact_no(s): return re.sub(r"\s", "", str(s)).upper()
def loose_no(s): return "".join(p.lstrip("0") for p in re.findall(r"[A-Z]+|\d+", str(s).upper()))

def ledger():
    con = sqlite3.connect(LEDGER)
    con.execute("create table if not exists billed(invoice_no,vendor,po,inv_date,item,qty,total)")
    return con

def record(inv, vendor, lines_used):
    con = ledger()
    for item, qty in lines_used:
        con.execute("insert into billed values(?,?,?,?,?,?,?)",
                    (inv["invoice_number"], vendor, inv["po_number"], inv["invoice_date"], item, qty, inv["total"]))
    con.commit(); con.close()

def check(inv, use_ledger=False):
    db = load()
    checks, used = [], []
    def add(name, status, detail): checks.append({"check": name, "result": status, "detail": detail})
    def finish(vendor=None):
        decision = max((c["result"] for c in checks if c["result"] in RANK), key=RANK.get, default="APPROVE")
        return {"decision": decision, "checks": checks, "vendor": vendor, "lines_used": used}

    # Vendor
    vendors = db["Approved_Vendors"]
    v = None
    for _, r in vendors.iterrows():
        if inv.get("vendor_tax_id") == r["Test Tax ID"] or similar(inv.get("vendor_name") or "", r["Vendor Name"]) > 0.85:
            v = r; break
    if v is None or v["Approved"] != "Yes":
        add("Approved vendor", "REJECT", f"{inv.get('vendor_name')} is not an approved vendor")
        return finish(None if v is None else v["Vendor Code"])
    code = v["Vendor Code"]
    add("Approved vendor", "APPROVE", f"{code} {v['Vendor Name']}")

    # Mandatory and unreadable fields
    unread = inv.get("unreadable_fields") or []
    missing = [f for f in ("invoice_number", "invoice_date", "total") if inv.get(f) in (None, "") and f not in unread]
    if missing: add("Mandatory fields", "HOLD", "Not on invoice: " + ", ".join(missing) + ". Ask vendor for a corrected copy")
    if unread: add("Readability", "REVIEW", "A person must read: " + ", ".join(unread))
    if not missing and not unread: add("Mandatory fields", "APPROVE", "All present")

    # Duplicates
    hist = db["Invoice_History"]
    past = [(r["Invoice No"], r["Vendor Code"], r["PO No"], str(r["Invoice Date"])[:10], r["Total (INR)"]) for _, r in hist.iterrows()]
    if use_ledger:
        con = ledger()
        past += con.execute("select distinct invoice_no,vendor,po,inv_date,total from billed").fetchall(); con.close()
    no = inv.get("invoice_number")
    for p_no, p_v, p_po, p_date, p_total in past:
        if p_v != code: continue
        if no and exact_no(no) == exact_no(p_no):
            add("Duplicate", "REJECT", f"Invoice {p_no} was already processed"); return finish(code)
        same = (p_po == inv.get("po_number") and p_date == inv.get("invoice_date")
                and inv.get("total") is not None and p_total is not None and abs(p_total - inv["total"]) <= ROUNDING)
        if same or (no and loose_no(no) == loose_no(p_no)):
            add("Duplicate", "REVIEW", f"Looks like {p_no} (number format, or same PO, date and total)"); return finish(code)
    add("Duplicate", "APPROVE", "No earlier match")

    # Bank account
    if inv.get("bank_account") and inv["bank_account"] != v["Bank Account on File"]:
        add("Bank account", "HOLD", f"Invoice shows {inv['bank_account']}, file has {v['Bank Account on File']}. Verify with a known contact")
    elif inv.get("bank_account"):
        add("Bank account", "APPROVE", "Matches vendor file")

    # Arithmetic
    lines = inv.get("lines") or []
    bad = [l["description"] for l in lines
           if None not in (l["qty"], l["unit_price"], l["amount"]) and abs(l["qty"] * l["unit_price"] - l["amount"]) > ROUNDING]
    disc, tax, total = inv.get("discount_amount") or 0, inv.get("tax_amount"), inv.get("total")
    if total is not None and lines and all(l["amount"] is not None for l in lines):
        goods = sum(l["amount"] for l in lines) - disc
        if inv.get("prices_include_tax"): expected = goods
        else:
            expected = goods + (tax or 0)
            if tax is None or abs(tax - goods * TAX_RATE) > ROUNDING:
                add("Tax", "REVIEW", f"Tax shown {tax}, expected {goods * TAX_RATE:,.2f}")
        if abs(expected - total) > ROUNDING: bad.append(f"total shows {total:,.2f}, lines give {expected:,.2f}")
        if not bad: add("Arithmetic", "APPROVE", "Lines, tax and total agree")
    if bad: add("Arithmetic", "HOLD", "Does not add up: " + "; ".join(bad))

    if inv.get("advance_paid"):
        add("Advance", "REVIEW", f"Advance of {inv['advance_paid']:,.2f} claimed; no payment record to verify it")

    # Purchase order
    pos = db["Purchase_Orders"]
    po_no = inv.get("po_number")
    if not po_no:
        found = set()
        for _, r in pos[pos["Vendor Code"] == code].iterrows():
            for l in lines:
                if l["unit_price"] == r["Unit Price (INR, pre-tax)"]: found.add(r["PO No"])
        add("PO reference", "REVIEW", "No PO number. Possible: " + (", ".join(sorted(found)) or "none") + ". A person must confirm")
        return finish(code)
    po = pos[pos["PO No"] == po_no]
    if po.empty:
        add("PO reference", "HOLD", f"{po_no} does not exist"); return finish(code)
    if po.iloc[0]["Vendor Code"] != code:
        add("PO reference", "HOLD", f"{po_no} belongs to {po.iloc[0]['Vendor Name']}"); return finish(code)
    add("PO reference", "APPROVE", f"{po_no} found for this vendor")
    if po.iloc[0]["Status"] != "Open":
        add("PO status", "HOLD", f"{po_no} is {po.iloc[0]['Status']}")
    if inv.get("invoice_date") and dt.date.fromisoformat(inv["invoice_date"]) < po.iloc[0]["PO Date"].date():
        add("Dates", "REVIEW", "Invoice is dated before the PO")

    grn = db["Goods_Receipts"]; grn = grn[grn["PO No"] == po_no]
    hist_qty = hist[hist["PO No"] == po_no]["Qty Billed"].sum() if len(po) == 1 else 0
    po_rows = po.to_dict("records")

    for l in lines:
        price = l["unit_price"]
        if price is None or l["qty"] is None:
            add("Line match", "REVIEW", f"{l['description']}: quantity or price unreadable"); continue
        net = price / (1 + TAX_RATE) if inv.get("prices_include_tax") else price
        best = max(po_rows, key=lambda r: similar(l["description"], r["Item"]))
        if similar(l["description"], best["Item"]) >= 0.85:
            matched = [(best, l["qty"], net)]
        else:  # is it one bundled line covering every PO line?
            value = sum(r["Ordered Qty"] * r["Unit Price (INR, pre-tax)"] for r in po_rows)
            if len(lines) == 1 and len(po_rows) > 1 and abs(net * l["qty"] - value) <= ROUNDING and all(r["Ordered Qty"] == l["qty"] for r in po_rows):
                add("Bundled line", "APPROVE", f"{l['description']} equals the {len(po_rows)} PO lines combined")
                matched = [(r, l["qty"], r["Unit Price (INR, pre-tax)"]) for r in po_rows]
            else:
                add("Line match", "REVIEW", f"'{l['description']}' cannot be matched to a line on {po_no}"); continue
        for row, qty, unit in matched:
            item, po_price = row["Item"], row["Unit Price (INR, pre-tax)"]
            if unit > po_price * (1 + PRICE_TOL) + 0.005:
                add("Price", "HOLD", f"{item}: billed {unit:,.2f}, PO {po_price:,.2f} ({unit / po_price - 1:+.1%})")
            else:
                add("Price", "APPROVE", f"{item}: billed {unit:,.2f}, PO {po_price:,.2f} ({unit / po_price - 1:+.1%})")
            r = grn[grn["Item"] == item]
            if r.empty:
                add("Receipt", "HOLD", f"{item}: no receipt or service confirmation"); continue
            accepted = r["Accepted Qty"].sum()
            before = hist_qty
            if use_ledger:
                con = ledger()
                before += con.execute("select coalesce(sum(qty),0) from billed where po=? and item=?", (po_no, item)).fetchone()[0]; con.close()
            left = accepted - before
            add("Quantity", "APPROVE" if qty <= left else "HOLD",
                f"{item}: billed {qty:g}, accepted {accepted:g}, billed earlier {before:g}, left {left:g}")
            used.append((item, qty))
    if not lines: add("Line match", "REVIEW", "No line items found")
    return finish(code)
