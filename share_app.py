"""Shareable version: sample invoices only. Show a saved Gemini reading, or call Gemini live.

The full app, with upload and live reading, is app.py.
"""
import json, os, sqlite3, tempfile, time, uuid
from pathlib import Path
import pandas as pd, pypdfium2 as pdfium, streamlit as st
from dotenv import load_dotenv
HERE = Path(__file__).parent
load_dotenv(HERE / ".env")
import rules
from extract import Invoice, MODEL, PROMPT
SAVED = json.loads((HERE / "saved_readings.json").read_text())
# Invoices Gemini has not read yet were read by Claude. Each one is labelled on screen.
READINGS, READER = {}, {}
for file, reader in [("claude_readings.json", "Claude"), ("saved_readings.json", "Gemini")]:
    for pdf, fields in json.loads((HERE / file).read_text())["invoices"].items():
        READINGS[pdf], READER[pdf] = fields, reader

st.set_page_config(page_title="Invoice to decision", layout="wide")
st.title("Invoice processing: from PDF to decision")

# Each visitor gets a private list of recorded approvals.
if "visitor" not in st.session_state:
    st.session_state.visitor = uuid.uuid4().hex

def ledger_path():
    return Path(tempfile.gettempdir()) / f"ledger_{st.session_state.visitor}.db"

def visitor_ledger():
    con = sqlite3.connect(ledger_path())
    con.execute("create table if not exists billed(invoice_no,vendor,po,inv_date,item,qty,total)")
    return con

rules.ledger = visitor_ledger

def api_key():
    """From .env on your computer, or from the host's secrets when deployed."""
    if os.getenv("GEMINI_API_KEY"):
        return os.getenv("GEMINI_API_KEY")
    try:
        return st.secrets.get("GEMINI_API_KEY")
    except Exception:  # no secrets file
        return None

def read_live(path, status):
    """Always call Gemini (no cache), so the visitor sees a real reading."""
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=api_key(), http_options=types.HttpOptions(timeout=90000))
    for attempt in range(1, 4):
        status.write(f"Attempt {attempt} of 3: sending the PDF to {MODEL} and waiting for the fields...")
        start = time.time()
        try:
            resp = client.models.generate_content(
                model=MODEL,
                contents=[types.Part.from_bytes(data=path.read_bytes(), mime_type="application/pdf"), PROMPT],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json", response_schema=Invoice, temperature=0))
            fields = Invoice.model_validate_json(resp.text).model_dump()
            status.write(f"Gemini replied in {time.time() - start:.0f} seconds.")
            return fields
        except Exception as e:
            busy = any(c in str(e) for c in ("429", "503", "504")) or "timed out" in str(e).lower()
            if attempt == 3 or not busy:
                raise
            status.write("Gemini is busy. Trying again shortly...")
            time.sleep(10 * attempt)

mode = st.sidebar.radio("How to read the invoice", ["Instant (saved reading)", "Live (call Gemini now)"])
live = mode.startswith("Live")
names = sorted(p.name for p in (HERE / "data" / "invoices").glob("*.pdf"))
name = st.sidebar.selectbox("Pick a sample invoice", names)
if live:
    st.sidebar.caption(f"{MODEL} reads the PDF while you watch. This can take a minute or more.")
else:
    st.sidebar.caption(f"Shows fields that {READER.get(name, 'a model')} read from this PDF earlier. The rules run now.")
if st.sidebar.button("Clear my recorded approvals"):
    ledger_path().unlink(missing_ok=True); st.sidebar.success("Cleared")

left, right = st.columns([2, 3])
path = HERE / "data" / "invoices" / name
left.image(pdfium.PdfDocument(str(path))[0].render(scale=1.6).to_pil(), caption=name)

with right:
    if not live:
        inv = READINGS.get(name)
        if inv is None:
            st.info("No saved reading for this invoice yet. Choose Live to read it now."); st.stop()
    else:
        readings = st.session_state.setdefault("live", {})
        if not api_key():
            st.warning("Live reading is not set up here. Choose Instant instead."); st.stop()
        if st.button("Read with Gemini now", type="primary"):
            readings.pop(name, None)
            with st.status("Reading the invoice...", expanded=True) as status:
                try:
                    readings[name] = read_live(path, status)
                    status.update(label="Invoice read. Rules applied below.", state="complete")
                except Exception:
                    status.update(label="Gemini did not answer", state="error")
                    st.error("Gemini is busy or unavailable. Try again, or choose Instant.")
        inv = readings.get(name)
        if inv is None:
            st.stop()
    st.caption(f"Fields read by {MODEL if live else READER[name]}" + (" just now" if live else " earlier"))
    out = rules.check(inv, use_ledger=True)
    box = {"APPROVE": st.success, "REVIEW": st.info, "HOLD": st.warning, "REJECT": st.error}[out["decision"]]
    reasons = [c["detail"] for c in out["checks"] if c["result"] == out["decision"]]
    box(f"**{out['decision']}**" + ("" if out["decision"] == "APPROVE" else " : " + "; ".join(reasons)))
    st.subheader("Checks")
    icon = {"APPROVE": "✅ Pass", "REVIEW": "🔎 Review", "HOLD": "⏸️ Hold", "REJECT": "❌ Reject"}
    st.dataframe(pd.DataFrame([{**c, "result": icon[c["result"]]} for c in out["checks"]]), hide_index=True, width="stretch")
    with st.expander("Extracted fields"):
        st.json(inv)
    if out["decision"] == "APPROVE" and st.button("Record this approval"):
        rules.record(inv, out["vendor"], out["lines_used"]); st.rerun()
