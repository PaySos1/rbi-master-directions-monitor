import datetime as dt
import hashlib
import json
import math
import os
import re
import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE = "https://rbi.org.in"
URL = BASE + "/notifications/master-directions"
STATE = "state.json"
PER_PAGE = 50
HEARTBEAT_DAYS = 7
HASH_PDFS = os.getenv("HASH_PDFS", "0") == "1"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
FIELDS = ("title", "date", "cat", "pdf", "size", "sha")
HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-IN,en;q=0.9",
    "Referer": "https://www.rbi.org.in/",
}


def fetch(u, tries=3):
    last = "unknown"
    for i in range(tries):
        try:
            r = requests.get(u, headers=HDR, timeout=60)
            if r.status_code == 200 and "Request Rejected" not in r.text[:600]:
                return r
            last = f"HTTP {r.status_code}: {r.text[:120]!r}"
        except requests.RequestException as e:
            last = str(e)[:150]
        time.sleep(5 * (i + 1))
    raise RuntimeError(f"Could not fetch {u} ({last})")


def tidy(t):
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\(\s+", "(", t)
    t = re.sub(r"\s+\)", ")", t)
    return re.sub(r"\s+,", ",", t)


def parse_page(html):
    s = BeautifulSoup(html, "html.parser")
    rows = []
    for li in s.select("li.results__row"):
        link = li.select_one(".card__title a") or li.select_one("a.card__link")
        if not link:
            continue
        for x in link.select(".sr-only"):
            x.decompose()
        title = tidy(link.get_text(" ", strip=True))
        detail = urljoin(BASE, link.get("href", ""))
        tag = li.select_one(".card__tag")
        tm = li.select_one("time.card__date")
        if tm is not None and tm.has_attr("datetime"):
            date = tm["datetime"][:10]
        else:
            date = tidy(tm.get_text()) if tm is not None else ""
        pdf = ""
        for a in li.find_all("a", href=True):
            if ".pdf" in a["href"].lower():
                pdf = urljoin(BASE, a["href"])
                break
        m = re.search(r"PDF\s*\(\s*([\d.,]+\s*[KMG]B)\s*\)", li.get_text(" ", strip=True), re.I)
        size = m.group(1).replace(" ", "") if m else ""
        key = detail if link.get("href") else (pdf or title + date)
        rows.append((key, {"title": title, "date": date, "cat": tidy(tag.get_text()) if tag else "",
                           "pdf": pdf, "size": size, "sha": ""}))
    m = re.search(r"of\s+(\d+)\s+results", s.get_text(" ", strip=True))
    return rows, (int(m.group(1)) if m else None)


def scrape():
    items = {}
    rows, total = parse_page(fetch(f"{URL}?per_page={PER_PAGE}&page=1").text)
    pages = math.ceil(total / PER_PAGE) if total else 1
    for n in range(1, pages + 1):
        if n > 1:
            time.sleep(1)
            rows, _ = parse_page(fetch(f"{URL}?per_page={PER_PAGE}&page={n}").text)
        for k, it in rows:
            items[k] = it
    if not items or (total and len(items) < 0.9 * total):
        raise RuntimeError(f"Parsed {len(items)} of {total} items; the page layout may have changed")
    return items, total


def pdf_hash(u):
    try:
        r = requests.get(u, headers=HDR, timeout=120)
        return hashlib.sha256(r.content).hexdigest() if r.status_code == 200 else ""
    except requests.RequestException:
        return ""


def diff(old, new):
    added = [k for k in new if k not in old]
    removed = [k for k in old if k not in new]
    changed = []
    for k in new:
        if k in old:
            d = [f for f in FIELDS if old[k].get(f, "") != new[k].get(f, "")]
            if d:
                changed.append((k, d))
    return added, removed, changed


def line(k, it):
    return f"- [{it['title']}]({k}) | {it['cat']} | {it['date']} | PDF {it['size']}: {it['pdf']}"


def write_alert(subject, body):
    with open("alert.md", "w", encoding="utf-8") as f:
        f.write(subject + "\n" + body[:60000])


def main():
    today = dt.datetime.now(IST).date()
    state = json.load(open(STATE, encoding="utf-8")) if os.path.exists(STATE) else {}
    old = state.get("items", {})
    try:
        new, total = scrape()
    except Exception as e:
        write_alert("RBI monitor: FETCH PROBLEM", f"{e}\n\nSource: {URL}")
        if not os.path.exists(STATE):
            json.dump({"items": {}}, open(STATE, "w", encoding="utf-8"))
        print("FETCH PROBLEM:", e)
        return
    print(f"Parsed {len(new)} of {total} items")
    if HASH_PDFS:
        for k, v in new.items():
            o = old.get(k, {})
            if o.get("pdf") == v["pdf"] and o.get("sha"):
                v["sha"] = o["sha"]
            elif v["pdf"]:
                v["sha"] = pdf_hash(v["pdf"])
                time.sleep(0.3)
    last = state.get("last_heartbeat")
    notified = False
    if not old:
        write_alert(f"RBI Master Directions monitor: baseline saved ({len(new)} items)",
                    f"Baseline stored from {URL}. Future changes will be reported here.")
        notified = True
    else:
        added, removed, changed = diff(old, new)
        if added or removed or changed:
            parts = []
            if added:
                parts.append("## New entries\n" + "\n".join(line(k, new[k]) for k in added))
            if changed:
                parts.append("## Changed entries\n" + "\n".join(
                    f"- [{new[k]['title']}]({k}) - changed: " + "; ".join(
                        f"{f}: {str(old[k].get(f, ''))[:120]} -> {str(new[k].get(f, ''))[:120]}" for f in d)
                    for k, d in changed))
            if removed:
                parts.append("## Removed entries\n" + "\n".join(line(k, old[k]) for k in removed))
            n = len(added) + len(removed) + len(changed)
            write_alert(f"RBI Master Directions: {n} change(s) detected", "\n\n".join(parts) + f"\n\nSource: {URL}")
            notified = True
        elif not last or (today - dt.date.fromisoformat(last)).days >= HEARTBEAT_DAYS:
            write_alert("RBI Master Directions weekly check: no changes",
                        f"No changes detected in {len(new)} entries.\n\nSource: {URL}")
            notified = True
    if notified:
        last = today.isoformat()
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump({"items": new, "last_heartbeat": last}, f, ensure_ascii=False, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
