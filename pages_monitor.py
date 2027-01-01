import json, os, re, sys, time
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

STATE_FILE = "pages_state.json"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
B = "https://web.rbi.org.in"
PAGES = [
    {"key": "press", "name": "Press Release", "url": B + "/Scripts/BS_PressReleaseDisplay.aspx", "mode": "rows", "scope": "table"},
    {"key": "circulars", "name": "Circulars", "url": B + "/scripts/BS_ViewMasterCirculardetails.aspx", "mode": "rows", "scope": "table"},
    {"key": "regulations", "name": "Regulations", "url": B + "/scripts/Regulations.aspx", "mode": "anchors", "scope": "#example-one"},
    {"key": "stats", "name": "Stats", "url": B + "/scripts/Statistics.aspx", "mode": "anchors", "scope": "table"},
]
SEP = " ||| "
SIZE = re.compile(r"\(?\s*\d[\d,.]*\s*(?:kb|mb)\s*\)?", re.I)
MAX_SHOW = 25


def norm(t):
    return re.sub(r"\s+", " ", SIZE.sub("", t)).strip()


def fetch(url):
    err = "unknown"
    for _ in range(3):
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=60)
            if r.status_code == 200 and "Request Rejected" not in r.text[:2000]:
                return r.text, None
            err = "HTTP %s%s" % (r.status_code, " (Request Rejected)" if "Request Rejected" in r.text[:2000] else "")
        except Exception as e:
            err = str(e)[:120]
        time.sleep(5)
    return None, err


def extract(html, p):
    soup = BeautifulSoup(html, "html.parser")
    for x in soup(["script", "style"]):
        x.decompose()
    roots = soup.select(p["scope"])
    seen, out = set(), []

    def add(e):
        if e not in seen:
            seen.add(e)
            out.append(e)

    for root in roots:
        if p["mode"] == "rows":
            for tr in root.find_all("tr"):
                if tr.find("table"):
                    continue
                text = norm(tr.get_text(" ", strip=True))
                if len(text) < 8:
                    continue
                a = tr.find("a", href=True)
                href = urljoin(p["url"], a["href"]) if a else ""
                add(text + SEP + href)
        else:
            for a in root.find_all("a", href=True):
                h = a["href"].strip()
                text = norm(a.get_text(" ", strip=True))
                if not text or h.startswith("#") or h.lower().startswith("javascript"):
                    continue
                add(text + SEP + urljoin(p["url"], h))
    return out


def show(e):
    t, _, h = e.partition(SEP)
    return "- %s%s" % (t, " ([link](%s))" % h if h else "")


def lines(items):
    s = [show(e) for e in items[:MAX_SHOW]]
    if len(items) > MAX_SHOW:
        s.append("- ...and %d more" % (len(items) - MAX_SHOW))
    return "\n".join(s)


def create_issue(title, body):
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    print("ISSUE:", title)
    if not (token and repo):
        print(body)
        return
    r = requests.post("https://api.github.com/repos/%s/issues" % repo,
                      headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"},
                                            json={"title": title, "body": ("@PaySos1\n\n" + body)[:60000]}, timeout=60)
    if r.status_code != 201:
        print("Issue creation failed:", r.status_code, r.text[:300])
        sys.exit(1)


def main():
    state = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {}
    meta = state.setdefault("_meta", {})
    now = datetime.now(timezone.utc)
    changes, errors, baseline = [], [], []

    for p in PAGES:
        k = p["key"]
        prev = state.get(k)
        html, err = fetch(p["url"])
        entries = extract(html, p) if html else []
        if html and not entries:
            err = "no entries found (page layout may have changed)"
        if err:
            if not (prev and prev.get("failed")):
                errors.append("- [%s](%s): %s" % (p["name"], p["url"], err))
            if prev:
                prev["failed"] = True
            else:
                state[k] = {"failed": True}
            continue
        if not prev or "entries" not in prev:
            state[k] = {"entries": entries, "failed": False}
            baseline.append("- [%s](%s): %d entries saved" % (p["name"], p["url"], len(entries)))
            continue
        old, new = set(prev["entries"]), set(entries)
        added = [e for e in entries if e not in old]
        removed = [e for e in prev["entries"] if e not in new] if p["mode"] == "anchors" else []
        if added or removed:
            changes.append((p, added, removed))
        state[k] = {"entries": entries, "failed": False}

    parts, title = [], None
    if changes:
        n = sum(len(a) + len(r) for _, a, r in changes)
        title = "RBI pages monitor: %d change(s) detected (%s)" % (n, ", ".join(p["name"] for p, _, _ in changes))
        for p, a, r in changes:
            parts.append("## [%s](%s)" % (p["name"], p["url"]))
            if a:
                parts.append("**New or changed entries:**\n" + lines(a))
            if r:
                parts.append("**Removed entries:**\n" + lines(r))
    if errors:
        title = title or "RBI pages monitor: could not read %d page(s)" % len(errors)
        parts.append("## Fetch problems\n" + "\n".join(errors))
    if baseline:
        title = title or "RBI pages monitor: baseline saved"
        parts.append("## Baseline\n" + "\n".join(baseline))

    last = meta.get("last_alert")
    if parts:
        create_issue(title, "\n\n".join(parts))
        meta["last_alert"] = now.isoformat()
    elif not last:
        meta["last_alert"] = now.isoformat()
    elif now - datetime.fromisoformat(last) >= timedelta(days=7):
        create_issue("RBI pages monitor: weekly notice, no changes",
                     "No changes in the last 7 days on: " + ", ".join("[%s](%s)" % (p["name"], p["url"]) for p in PAGES))
        meta["last_alert"] = now.isoformat()
    else:
        print("No changes.")

    json.dump(state, open(STATE_FILE, "w"), indent=1, ensure_ascii=False)


main()
