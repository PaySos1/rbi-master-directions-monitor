import os, re, json, hashlib, smtplib, datetime as dt
from email.message import EmailMessage
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

URL = "https://www.rbi.org.in/Scripts/BS_ViewMasterDirections.aspx"
STATE = "state.json"
HDR = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36", "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8", "Accept-Language": "en-IN,en;q=0.9", "Referer": "https://www.rbi.org.in/"}
HASH_PDFS = os.getenv("HASH_PDFS", "1") == "1"
HEARTBEAT_DAYS = 7

def fetch(u):
    r = requests.get(u, headers=HDR, timeout=60)
    r.raise_for_status()
    return r

def parse():
    raw = fetch(URL).text
    open("debug.html", "w", encoding="utf-8").write(raw)
    soup = BeautifulSoup(raw, "html.parser")
    items, category, date = {}, "", ""
    for tr in soup.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
        if not cells:
            continue
        links = tr.find_all("a", href=True)
        if not links:
            txt = cells[0]
            if re.fullmatch(r"[A-Z][a-z]{2} \d{2}, \d{4}", txt):
                date = txt
            elif txt:
                category = txt
            continue
        for a in links:
            title = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
            href = urljoin(URL, a["href"])
            if not title or href.lower().startswith("javascript"):
                continue
            size = next((c for c in cells if re.fullmatch(r"\d+ ?kb", c, re.I)), "")
            items[href] = {"title": title, "category": category, "date": date, "size": size}
    return items

def pdf_hash(u):
    try:
        r = fetch(u)
        return hashlib.sha256(r.content).hexdigest()
    except Exception:
        return None

def diff(old, new):
    out = []
    for k, v in new.items():
        if k not in old:
            out.append(f"NEW: [{v['category']}] {v['title']} ({v['date']})\n  {k}")
        else:
            o = old[k]
            for f in ("title", "date", "size", "category", "pdf_sha"):
                if o.get(f) != v.get(f) and not (f == "pdf_sha" and (o.get(f) is None or v.get(f) is None)):
                    out.append(f"CHANGED {f}: {v['title']}\n  was: {o.get(f)}\n  now: {v.get(f)}\n  {k}")
    for k, o in old.items():
        if k not in new:
            out.append(f"REMOVED: [{o['category']}] {o['title']}\n  {k}")
    return out

def send(subject, body):
    with open("alert.md", "w", encoding="utf-8") as f:
        f.write(subject + "\n" + body[:60000])
def main():
    today = dt.date.today()
    state = json.load(open(STATE)) if os.path.exists(STATE) else {}
    old = state.get("items", {})
    new = parse()
    if len(new) < 20:
        send("RBI monitor: PARSER WARNING", f"Only {len(new)} items parsed from {URL}. The page layout may have changed.\n\nPage start:\n" + open("debug.html", encoding="utf-8").read()[:1500])
        return
    if HASH_PDFS:
        for k, v in new.items():
            if k.lower().endswith(".pdf") or "rdocs" in k.lower():
                v["pdf_sha"] = pdf_hash(k)
    first_run = not old
    changes = [] if first_run else diff(old, new)
    last_sent = dt.date.fromisoformat(state["last_email"]) if state.get("last_email") else None
    if first_run:
        send("RBI Master Directions monitor: baseline saved", f"Tracking {len(new)} items on {URL}.")
        last_sent = today
    elif changes:
        send(f"RBI Master Directions: {len(changes)} change(s) on {today}",
             f"Page: {URL}\n\n" + "\n\n".join(changes))
        last_sent = today
    elif last_sent is None or (today - last_sent).days >= HEARTBEAT_DAYS:
        send(f"RBI Master Directions: no changes (week to {today})",
             f"No changes were recorded on {URL} in the last {HEARTBEAT_DAYS} days.")
        last_sent = today
    json.dump({"items": new, "last_email": last_sent.isoformat(), "checked": today.isoformat()},
              open(STATE, "w"), indent=1, sort_keys=True)

if __name__ == "__main__":
    main()