import base64, json,time
from datetime import datetime, timedelta

import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title="PawlX Bill Reader", layout="centered")
S = st.secrets
ERP = S["ERP_URL"].rstrip("/")
HDR = {"Authorization": f"token {S['ERP_API_KEY']}:{S['ERP_API_SECRET']}"}
COMPANY = S["COMPANY_NAME"]
MODEL = S.get("GEMINI_MODEL", "gemini-3.8-flash")
ss = st.session_state
ss.setdefault("step", 0)
ss.setdefault("bid", 0)
ss.setdefault("data", None)

# ---------- simple password ----------
if not ss.get("ok"):
    pw = st.text_input("Password", type="password")
    if pw and pw == S["APP_PASSWORD"]:
        ss.ok = True
        st.rerun()
    st.stop()

# ---------- ERPNext helpers ----------
def err(r):
    try:
        j = r.json()
        m = j.get("exception") or j.get("_server_messages") or r.text
    except Exception:
        m = r.text
    return f"{r.status_code}: {str(m)[:700]}"

def erp_get(path, params=None):
    r = requests.get(f"{ERP}/api/{path}", headers=HDR, params=params, timeout=60)
    if not r.ok:
        raise RuntimeError(err(r))
    return r.json()["data"]

def erp_send(method, path, body):
    r = requests.request(method, f"{ERP}/api/{path}", headers=HDR, json=body, timeout=60)
    if not r.ok:
        raise RuntimeError(err(r))
    return r.json()["data"]

def lst(doctype, filters=None, fields=None, limit=2000):
    return erp_get(f"resource/{doctype}", {
        "filters": json.dumps(filters or []),
        "fields": json.dumps(fields or ["name"]),
        "limit_page_length": limit})

# ---------- Gemini reading ----------
PROMPT = """You read Indian GST tax invoices. Return ONLY JSON:
{"supplier":{"name":"","gstin":"","address_line1":"","address_line2":"","city":"","state":"","pincode":"","phone":"","email":""},
 "bill_no":"","bill_date":"YYYY-MM-DD","po_no":"","payment_days":0,
 "items":[{"item_code":"","item_name":"","hsn":"","qty":0,"uom":"","rate":0,"gst_rate":0}],
 "grand_total":0}
The supplier is the SELLER who issued the invoice (top of the page), NOT the buyer/consignee.
Use "" or 0 when a value is missing. Do not guess."""



MODELS = [
    S.get("GEMINI_MODEL", "gemini-3.5-flash-lite"),
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
]


def extract(b, mime):
  body = {
      "contents": [{
          "parts": [
              {"text": PROMPT},
              {
                  "inline_data": {
                      "mime_type": mime,
                      "data": base64.b64encode(b).decode(),
                  }
              },
          ]
      }],
      "generationConfig": {
          "responseMimeType": "application/json",
          "temperature": 0,
      },
  }
  last_err = None
  for model_name in MODELS:
    for attempt in range(2):
      r = requests.post(
          f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent",
          params={"key": S["GEMINI_API_KEY"]},
          json=body,
          timeout=120,
      )
      if r.status_code in (429, 503):
        last_err = f"{model_name} -> {r.status_code}: {r.text[:400]}"
        time.sleep(2 * (attempt + 1))
        continue
      if not r.ok:
        raise RuntimeError(f"{model_name} -> {r.status_code}: {r.text[:700]}")
      return json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
  raise RuntimeError(f"All models busy right now. Last error: {last_err}")
# ---------- UI ----------
st.title("PawlX Bill Reader")
st.caption(f"Company: {COMPANY}")

f = st.file_uploader("Upload supplier bill (photo or PDF)", type=["jpg", "jpeg", "png", "pdf"])
if f and st.button("Read bill"):
    with st.spinner("Reading bill..."):
        try:
            ss.data = extract(f.getvalue(), f.type or "image/jpeg")
            ss.bid += 1
            ss.step = 1
            for k in ("supplier", "items_final"):
                ss.pop(k, None)
        except Exception as e:
            st.error(f"Could not read the bill: {e}")

if ss.step >= 1 and ss.data:
    d, b = ss.data, ss.bid
    sp = d.get("supplier", {})
    st.subheader("1. Check what was read")
    sname = st.text_input("Supplier name", sp.get("name", ""), key=f"sn{b}")
    gstin = st.text_input("Supplier GSTIN", sp.get("gstin", ""), key=f"gs{b}").strip().upper()
    bill_no = st.text_input("Bill number", d.get("bill_no", ""), key=f"bn{b}")
    bill_date = st.text_input("Bill date (YYYY-MM-DD)", d.get("bill_date", ""), key=f"bd{b}")
    cols = ["item_code", "item_name", "hsn", "qty", "uom", "rate"]
    df = pd.DataFrame([{c: it.get(c, "") for c in cols} for it in d.get("items", [])], columns=cols)
    df = st.data_editor(df, key=f"ed{b}", num_rows="dynamic", use_container_width=True)
    st.write(f"Bill total on paper: ₹{d.get('grand_total', 0)}")
    if ss.step == 1 and st.button("Details are correct, go to supplier"):
        ss.step = 2
        st.rerun()

if ss.step >= 2 and ss.data:
    st.subheader("2. Supplier")
    if "supplier" not in ss:
        found = lst("Supplier", [["gstin", "=", gstin]], ["name", "supplier_name"]) if gstin else []
        if found:
            st.success(f"Supplier exists: {found[0]['name']}")
            if st.button("Use this supplier"):
                ss.supplier = found[0]["name"]
                ss.step = 3
                st.rerun()
        else:
            st.warning("New supplier. It will be created with the details below.")
            a1 = st.text_input("Address line 1", sp.get("address_line1", ""), key=f"a1{b}")
            a2 = st.text_input("Address line 2", sp.get("address_line2", ""), key=f"a2{b}")
            city = st.text_input("City", sp.get("city", ""), key=f"ci{b}")
            state = st.text_input("State", sp.get("state", ""), key=f"st{b}")
            pin = st.text_input("Pincode", sp.get("pincode", ""), key=f"pi{b}")
            groups = [g["name"] for g in lst("Supplier Group", [["is_group", "=", 0]])]
            grp = st.selectbox("Supplier group", groups)
            if st.button("Create supplier"):
                try:
                    doc = erp_send("POST", "resource/Supplier", {
                        "supplier_name": sname, "supplier_type": "Company",
                        "supplier_group": grp, "country": "India",
                        "gstin": gstin, "gst_category": "Registered Regular"})
                    ss.supplier = doc["name"]
                    try:
                        erp_send("POST", "resource/Address", {
                            "address_title": sname, "address_type": "Billing",
                            "address_line1": a1, "address_line2": a2, "city": city,
                            "state": state, "pincode": pin, "country": "India",
                            "gstin": gstin, "gst_category": "Registered Regular",
                            "links": [{"link_doctype": "Supplier", "link_name": doc["name"]}]})
                    except Exception as e:
                        st.warning(f"Supplier created, but address failed: {e}")
                    ss.step = 3
                    st.rerun()
                except Exception as e:
                    st.error(f"Supplier not created: {e}")
    else:
        st.success(f"Supplier: {ss.supplier}")

if ss.step >= 3 and ss.data:
    st.subheader("3. Items")
    all_items = lst("Item", [["disabled", "=", 0]], ["name", "item_name"])
    labels = {i["name"]: f"{i['name']} - {i['item_name']}" for i in all_items}

    def match(row):
        code, name = str(row["item_code"]).strip(), str(row["item_name"]).strip()
        if code:
            r = lst("Item", [["Item Supplier", "supplier", "=", ss.supplier],
                             ["Item Supplier", "supplier_part_no", "=", code]], ["name"])
            if r: return r[0]["name"], "supplier's own code"
            r = lst("Item", [["item_code", "=", code]], ["name"])
            if r: return r[0]["name"], "same item code"
        if name:
            r = lst("Item", [["item_name", "=", name]], ["name"])
            if r: return r[0]["name"], "same item name"
        return None, ""

    if "items_final" not in ss:
        groups = [g["name"] for g in lst("Item Group", [["is_group", "=", 0]])]
        uoms = [u["name"] for u in lst("UOM")]
        grp = st.selectbox("Item group for NEW items", groups)
        plan = []
        for i, row in df.iterrows():
            st.markdown(f"**Line {i+1}: {row['item_code']} {row['item_name']}**")
            m, why = match(row)
            if m:
                st.success(f"Found: {labels.get(m, m)} ({why})")
                ch = st.radio("Action", ["Use this item", "Create new item instead"], key=f"r{b}{i}")
                plan.append((row, ch, m))
            else:
                st.warning("Not found in ERP")
                ch = st.radio("Action", ["Create new item", "Add as alias to existing item"], key=f"r{b}{i}")
                tgt = None
                if ch.startswith("Add"):
                    tgt = st.selectbox("Existing item", list(labels), format_func=lambda x: labels[x], key=f"t{b}{i}")
                plan.append((row, ch, tgt))
        if st.button("Confirm items"):
            final, ok = [], True
            for row, ch, tgt in plan:
                try:
                    code = str(row["item_code"]).strip() or str(row["item_name"]).strip()[:100]
                    if ch == "Use this item":
                        final.append((tgt, row))
                    elif ch.startswith("Add"):
                        doc = erp_get(f"resource/Item/{tgt}")
                        rows = doc.get("supplier_items", [])
                        if not any(r.get("supplier") == ss.supplier and r.get("supplier_part_no") == code for r in rows):
                            rows.append({"supplier": ss.supplier, "supplier_part_no": code})
                            erp_send("PUT", f"resource/Item/{tgt}", {"supplier_items": rows})
                        final.append((tgt, row))
                    else:
                        u = next((x for x in uoms if x.lower() == str(row["uom"]).strip().lower()), "Nos")
                        body = {"item_code": code, "item_name": str(row["item_name"]) or code,
                                "item_group": grp, "stock_uom": u, "is_stock_item": 1,
                                "supplier_items": [{"supplier": ss.supplier, "supplier_part_no": code}]}
                        hsn = str(row["hsn"]).strip()
                        try:
                            doc = erp_send("POST", "resource/Item", {**body, "gst_hsn_code": hsn} if hsn else body)
                        except Exception:
                            doc = erp_send("POST", "resource/Item", body)
                            st.warning(f"{code}: created without HSN {hsn} (add it by hand)")
                        final.append((doc["name"], row))
                except Exception as e:
                    ok = False
                    st.error(f"Line failed ({row['item_name']}): {e}")
            if ok:
                ss.items_final = final
                ss.step = 4
                st.rerun()
    else:
        st.success("Items confirmed: " + ", ".join(c for c, _ in ss.items_final))

if ss.step >= 4 and ss.data and "items_final" in ss:
    st.subheader("4. Purchase Invoice (draft)")
    dup = lst("Purchase Invoice", [["supplier", "=", ss.supplier], ["bill_no", "=", bill_no], ["docstatus", "!=", 2]])
    if dup:
        st.error(f"This bill is already entered: {dup[0]['name']}. Stopped.")
        st.stop()
    whs = [w["name"] for w in lst("Warehouse", [["company", "=", COMPANY], ["is_group", "=", 0]])]
    tpls = [t["name"] for t in lst("Purchase Taxes and Charges Template", [["company", "=", COMPANY]])]
    wh = st.selectbox("Receive stock into warehouse", whs)
    tpl = st.selectbox("GST tax template (in-state for same-state bills)", tpls) if tpls else None
    if st.button("Save draft invoice"):
        try:
            taxes = []
            if tpl:
                t = erp_get(f"resource/Purchase Taxes and Charges Template/{tpl}")
                keep = ["charge_type", "account_head", "description", "rate", "add_deduct_tax",
                        "category", "row_id", "cost_center", "included_in_print_rate"]
                taxes = [{k: r[k] for k in keep if r.get(k) not in (None, "")} for r in t.get("taxes", [])]
            lines = []
            for code, row in ss.items_final:
                uom = erp_get(f"resource/Item/{code}")["stock_uom"]
                lines.append({"item_code": code, "qty": float(row["qty"]), "rate": float(row["rate"]),
                              "uom": uom, "warehouse": wh})
            due = (datetime.strptime(bill_date, "%Y-%m-%d") + timedelta(days=int(d.get("payment_days") or 0))).strftime("%Y-%m-%d")
            inv = erp_send("POST", "resource/Purchase Invoice", {
                "company": COMPANY, "supplier": ss.supplier, "bill_no": bill_no, "bill_date": bill_date,
                "posting_date": bill_date, "set_posting_time": 1, "due_date": due, "update_stock": 1,
                "taxes_and_charges": tpl, "taxes": taxes, "items": lines})
            st.success(f"Draft saved: {inv['name']}")
            st.write(f"ERPNext total ₹{inv.get('grand_total')} vs bill ₹{d.get('grand_total')}")
            st.markdown(f"[Open in ERPNext to check and submit]({ERP}/app/purchase-invoice/{inv['name']})")
        except Exception as e:
            st.error(f"Invoice not saved: {e}")
