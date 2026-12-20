"""Shared helpers for the Neovarsity server automations.

Everything that talks to WebEngage or the CRM goes through a headless Chromium
that reuses the login you made once with ./login.sh. Supabase goes through the
neo-ingest edge function; Google Sheets through a service account; Slack through
a bot token.
"""
import datetime as dt
import json
import logging
import os
import re
import sys
import time
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent.parent
PROFILE_DIR = BASE / "profile"
STATE_FILE = BASE / "state.json"
LOG_DIR = BASE / "logs"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# Everything account-specific (IDs, staff emails, dates) lives in settings.json on the server,
# which is never committed. settings.example.json shows the shape with masked values.
_SETTINGS_FILE = BASE / "settings.json"
S = json.loads(_SETTINGS_FILE.read_text()) if _SETTINGS_FILE.exists() else \
    json.loads((BASE / "settings.example.json").read_text())

WE_ACCOUNT = S["webengage_account"]
WE_ORIGIN = "https://dashboard.webengage.com"
CRM_ORIGIN = S["crm_origin"]
INGEST_URL = S["ingest_url"]
ADMIN_OWNER_ID = S["crm_admin_owner_id"]
MARKED_OK = "Activity Marked in CRM – Sheet Updated"
_DOMAIN = S.get("staff_email_domain", "example.com")


def _bda_set(users):
    return {f"{u}@{_DOMAIN}".lower() for u in users}


# Programs handled by the same jobs. Order matters: a campaign carrying both tags belongs to the first.
PROGRAMS = [
    {"key": p["key"], "label": p["label"], "tag": p["webengage_tag"], "tab_prefix": p["tab_prefix"],
     "mark_from": p["mark_from"], "bdas": _bda_set(p["bda_usernames"]),
     "extra_bda_names": set(p.get("extra_bda_owner_names", []))}
    for p in S["programs"]
]
BDA_EMAILS = PROGRAMS[0]["bdas"]
EXTRA_BDA_NAMES = PROGRAMS[0]["extra_bda_names"]
IITR_BDA_EMAILS = next((p["bdas"] for p in PROGRAMS if p["key"] == "iitr"), set())


def program_by_prefix(tab_title):
    for p in sorted(PROGRAMS, key=lambda p: -len(p["tab_prefix"])):
        if tab_title.startswith(p["tab_prefix"]):
            return p
    return PROGRAMS[0]


# ---------------------------------------------------------------- config / logs
def load_config():
    cfg_file = BASE / "config.env"
    if cfg_file.exists():
        for line in cfg_file.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return os.environ


CFG = load_config()


def setup_log(job):
    LOG_DIR.mkdir(exist_ok=True)
    log = logging.getLogger(job)
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fh = logging.FileHandler(LOG_DIR / f"{job}-{dt.datetime.now(IST):%Y%m%d}.log")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.addHandler(fh)
    log.addHandler(sh)
    return log


def now_ist():
    return dt.datetime.now(IST)


def parse_iso(s):
    if not s:
        return None
    s = str(s).replace("Z", "+00:00")
    s = re.sub(r"(\.\d{3})\d*", r"\1", s)
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def fmt_ist(d, f="%Y-%m-%d %H:%M:%S"):
    return d.astimezone(IST).strftime(f) if d else ""


def human_ist(d):
    """'6 Dec 2026, 12:00 PM IST'"""
    if not d:
        return ""
    d = d.astimezone(IST)
    return f"{d.day} {d:%b %Y}, {d:%I:%M %p}".replace(", 0", ", ") + " IST"


def tab_date(d=None):
    d = d or now_ist()
    return f"{d.day} {d:%b %Y}"


# ---------------------------------------------------------------- browser
class SessionExpired(Exception):
    pass


class Browser:
    """Headless Chromium with the saved login. Use as a context manager."""

    def __init__(self, headless=True):
        self.headless = headless

    def __enter__(self):
        # Only one browser at a time: the CRM rotates its login token on every use, and two
        # processes using the same token at once would make the CRM revoke the login.
        import fcntl
        self._lock = open(BASE / ".browser.lock", "w")
        fcntl.flock(self._lock, fcntl.LOCK_EX)
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        # state.json is the ONLY copy of the login. The CRM rotates its token on every refresh and
        # revokes the login if an old token is ever used again, so the latest cookies must always
        # be saved (right after every refresh, and at exit) and nothing else may hold older ones.
        self._browser = self._pw.chromium.launch(headless=self.headless,
                                                 args=["--no-sandbox", "--disable-dev-shm-usage"])
        self.ctx = self._browser.new_context(
            storage_state=str(STATE_FILE) if STATE_FILE.exists() else None,
            user_agent=UA, viewport={"width": 1280, "height": 800})
        return self

    def save_state(self):
        try:
            tmp = STATE_FILE.with_suffix(".tmp")
            self.ctx.storage_state(path=str(tmp))
            os.chmod(tmp, 0o600)
            os.replace(tmp, STATE_FILE)
        except Exception:
            pass

    def __exit__(self, *exc):
        self.save_state()
        try:
            self.ctx.close()
            self._browser.close()
        finally:
            self._pw.stop()
            self._lock.close()

    def origin_page(self, origin):
        """An empty page on the origin, so fetch() is same-origin and sends the cookies.
        The page is served locally (never from the site), so none of the site's own JavaScript
        runs: the CRM app refreshes its login token on load, and two refreshes racing with the
        same token make the CRM revoke the whole login."""
        p = self.ctx.new_page()
        blank = origin + "/__neo_blank__"
        p.route(blank, lambda r: r.fulfill(status=200, content_type="text/html",
                                           body="<!doctype html><title>neo</title>"))
        p.goto(blank, wait_until="domcontentloaded", timeout=45000)
        return p


_FETCH_JS = """async (a) => {
  const out = [];
  const one = async (q) => {
    for (let i = 0; i < 3; i++) {
      try {
        const r = await fetch(q.url, {method: q.method || 'GET', credentials: 'include',
          headers: q.headers || {}, body: q.body == null ? undefined : q.body});
        return {s: r.status, t: await r.text()};
      } catch (e) { if (i === 2) return {s: 0, t: String(e)}; await new Promise(z => setTimeout(z, 1500)); }
    }
  };
  for (let i = 0; i < a.length; i += 8) out.push(...await Promise.all(a.slice(i, i + 8).map(one)));
  return out;
}"""


def fetch_many(page, reqs):
    """reqs: list of {url, method, headers, body(str)} -> list of (status, text)."""
    res = []
    for i in range(0, len(reqs), 64):
        res += [(r["s"], r["t"]) for r in page.evaluate(_FETCH_JS, reqs[i:i + 64])]
    return res


def fetch_json(page, url, method="GET", body=None, headers=None):
    (s, t), = fetch_many(page, [{"url": url, "method": method,
                                 "body": None if body is None else (body if isinstance(body, str) else json.dumps(body)),
                                 "headers": headers or {}}])
    try:
        return s, json.loads(t)
    except Exception:
        return s, t


# ---------------------------------------------------------------- WebEngage
class WebEngage:
    def __init__(self, br):
        self.p = br.origin_page(WE_ORIGIN)

    def get(self, path):
        s, j = fetch_json(self.p, path)
        if s in (401, 403) or (isinstance(j, str) and "<html" in j.lower()):
            raise SessionExpired(f"WebEngage returned {s} for {path}")
        if s != 200:
            raise RuntimeError(f"WebEngage {s} for {path}: {str(j)[:200]}")
        return j

    def check(self):
        self.get(f"/api/v1/accounts/{WE_ACCOUNT}/emails?noView=true&pageNo=1&pageSize=1&tags=neovarsity&propertyNames=&properties=")

    def campaigns(self, kind, tag="neovarsity", pages=3):  # kind: emails | whatsapp-messages
        out = []
        for n in range(1, pages + 1):
            j = self.get(f"/api/v1/accounts/{WE_ACCOUNT}/{kind}?noView=true&pageNo={n}&pageSize=10&tags={tag}&propertyNames=&properties=")
            got = (j.get("response", {}).get("data", {}) or {}).get("contents", []) or []
            out += got
            if len(got) < 10:
                break
        return out

    def detail(self, kind, cid):
        from urllib.parse import quote
        return self.get(f"/api/v1/accounts/{WE_ACCOUNT}/{kind}/{quote(cid)}").get("response", {}).get("data", {}) or {}

    def users(self, kind, cid, start):
        """All engagement rows -> list of tuples (email, status, sent, delivered, views, view_at, clicks, click_at)."""
        from urllib.parse import quote
        typ = "EMAIL" if kind == "emails" else "WHATSAPP"
        frm = (start - dt.timedelta(days=1)).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        to = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        rows, cursor = [], None
        for _ in range(80):
            u = (f"/api/v3/accounts/{WE_ACCOUNT}/{kind}/{quote(cid)}/list-users?type={typ}&size=1000"
                 f"&viewType=engagement&from={frm}&to={to}" + (f"&cursor={quote(cursor)}" if cursor else ""))
            d = self.get(u).get("response", {}).get("data", {}) or {}
            st = d.get("stats") or []
            for x in st:
                rows.append(((x.get("user_id") or "").strip(), x.get("message_status"), x.get("sent_date"),
                             x.get("delivery_date"), x.get("view_count") or 0, x.get("view_date"),
                             x.get("click_count") or 0, x.get("click_date")))
            cursor = d.get("cursor")
            if not st or not cursor:
                break
        return rows


# ---------------------------------------------------------------- CRM
def _lead_query(email):
    return ('{ leadResults(searchFilter:{operator:"AND",levels:[{level:0,operator:"OR",criteria:['
            '{conditionKey:"lead_attributes.EmailAddress",conditionComparator:"contain",'
            'conditionValue:{value:%s}}]}]}, limit:10, schemaNames:["EmailAddress","OwnerId"])'
            '{ leads{ leadUuid email owner{ email fullName } } } }' % json.dumps(email))


def _acts_query(uuid, ids, cursor=None, limit=50):
    return ('{ leadActivities(leadUuid:%s, activityIds:[%s], limit:%d%s)'
            '{ leadActivities{ leadActivityUuid activityId activityNote activityTime } pageInfo{ hasNextPage endCursor } } }'
            % (json.dumps(uuid), ",".join(str(int(i)) for i in ids), limit,
               f", cursor:{json.dumps(cursor)}" if cursor else ""))


class CRM:
    def __init__(self, br):
        self.br = br
        self.p = br.origin_page(CRM_ORIGIN)
        self._tok, self._tok_at = None, 0

    def token(self):
        if self._tok and time.time() - self._tok_at < 240:
            return self._tok
        s, j = fetch_json(self.p, "/core/refresh")
        if s == 200:
            self.br.save_state()  # the refresh rotated the token: persist the new one at once
        if s != 200 or not isinstance(j, dict) or not j.get("token"):
            raise SessionExpired(f"CRM /core/refresh returned {s}")
        self._tok, self._tok_at = j["token"], time.time()
        return self._tok

    def check(self):
        self.token()

    def gql_many(self, queries):
        hdr = {"content-type": "application/json", "authorization": "Bearer " + self.token()}
        res = fetch_many(self.p, [{"url": "/core/graphql", "method": "POST", "headers": hdr,
                                   "body": json.dumps({"query": q})} for q in queries])
        out = []
        for s, t in res:
            try:
                out.append(json.loads(t))
            except Exception:
                out.append({"errors": [{"message": f"HTTP {s}: {t[:150]}"}]})
        return out

    def find_leads(self, emails):
        """email -> (lead dict | None, error str | None). Exact case-insensitive match, one retry."""
        emails = list(dict.fromkeys(e.lower() for e in emails))
        result, todo = {}, emails
        for attempt in range(2):
            if not todo:
                break
            nxt = []
            for e, j in zip(todo, self.gql_many([_lead_query(e) for e in todo])):
                leads = [l for l in ((j.get("data") or {}).get("leadResults") or {}).get("leads") or []
                         if (l.get("email") or "").lower() == e]
                if not j.get("errors") and len(leads) == 1:
                    result[e] = (leads[0], None)
                else:
                    err = json.dumps(j["errors"])[:150] if j.get("errors") else f"matches={len(leads)}"
                    result[e] = (None, err)
                    nxt.append(e)
            todo = nxt
        return result

    def activities_many(self, uuids, ids):
        """uuid -> list of activities (all pages)."""
        out = {u: [] for u in uuids}
        pending = {u: None for u in uuids}
        for _ in range(10):
            if not pending:
                break
            keys = list(pending)
            res = self.gql_many([_acts_query(u, ids, pending[u]) for u in keys])
            nxt = {}
            for u, j in zip(keys, res):
                d = (j.get("data") or {}).get("leadActivities") or {}
                out[u] += d.get("leadActivities") or []
                pi = d.get("pageInfo") or {}
                if pi.get("hasNextPage") and pi.get("endCursor"):
                    nxt[u] = pi["endCursor"]
            pending = nxt
        return out

    def create_activity(self, uuid, activity_id, attrs):
        hdr = {"content-type": "application/json", "authorization": "Bearer " + self.token()}
        s, j = fetch_json(self.p, f"/core/v1/leads/{uuid}/lead_activities/", "POST",
                          {"activity_id": str(activity_id), "activity_attributes": attrs}, hdr)
        aid = None
        try:
            aid = j["data"]["Message"]["Id"]
        except Exception:
            pass
        return s, aid, (json.dumps(j) if not isinstance(j, str) else j)[:200]


# ---------------------------------------------------------------- Supabase (neo-ingest)
def ingest(body, tries=3):
    last = None
    for i in range(tries):
        try:
            r = requests.post(INGEST_URL, json=body, timeout=120,
                              headers={"x-ingest-token": CFG["INGEST_TOKEN"]})
            if r.status_code == 200:
                return r.json()
            last = f"{r.status_code} {r.text[:200]}"
        except Exception as e:
            last = str(e)
        time.sleep(3 * (i + 1))
    raise RuntimeError(f"neo-ingest failed: {last}")


def ingest_read(name, campaign_ids=None):
    rows, frm = [], 0
    while True:
        j = ingest({"read": name, "from": frm, **({"campaign_ids": campaign_ids} if campaign_ids else {})})
        batch = j.get("rows") or []
        rows += batch
        if len(batch) < 1000:
            return rows
        frm += 1000


# ---------------------------------------------------------------- Google Sheets
def sheets():
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    from googleapiclient import http as _gh
    if not getattr(_gh.HttpRequest.execute, "_neo_retry", False):  # Google answers 5xx/429 now and then: retry
        _orig = _gh.HttpRequest.execute

        def _execute(self, http=None, num_retries=0):
            return _orig(self, http=http, num_retries=max(num_retries, 6))
        _execute._neo_retry = True
        _gh.HttpRequest.execute = _execute
    creds = service_account.Credentials.from_service_account_file(
        str(BASE / CFG.get("GOOGLE_SA_FILE", "google-sa.json")),
        scopes=["https://www.googleapis.com/auth/spreadsheets"])
    return build("sheets", "v4", credentials=creds, cache_discovery=False).spreadsheets()


# ---------------------------------------------------------------- Slack
def slack_dm(user_id, text):
    tok = CFG.get("SLACK_BOT_TOKEN", "")
    if not tok.startswith("xoxb-"):
        return False
    h = {"authorization": "Bearer " + tok}
    o = requests.post("https://slack.com/api/conversations.open", headers=h, json={"users": user_id}, timeout=30).json()
    channel = o["channel"]["id"] if o.get("ok") else user_id  # without im:write, post to the app's DM by user id
    r = requests.post("https://slack.com/api/chat.postMessage", headers=h,
                      json={"channel": channel, "text": text, "unfurl_links": False}, timeout=30).json()
    if not r.get("ok"):
        raise RuntimeError(f"Slack chat.postMessage: {r.get('error')}")
    return True


def slack_dm_chunks(user_id, lines, header):
    msgs, cur = [], header
    for ln in lines:
        if len(cur) + len(ln) + 1 > 4800:
            msgs.append(cur)
            cur = "(cont.)"
        cur += "\n" + ln
    msgs.append(cur)
    for m in msgs:
        slack_dm(user_id, m)
    return len(msgs)


def notify_owner(text):
    """Message for the person who owns these automations."""
    try:
        return slack_dm(CFG.get("OWNER_SLACK_ID") or S["slack_owner_id"], text)
    except Exception:
        return False


def session_expired_message(job, err):
    return (f":warning: Neovarsity {job} on the Oracle server could not run: a login has expired ({err}).\n"
            "To fix (2 min): on your Mac run `ssh -L 6080:localhost:6080 oracle`, then `~/neo-automation/login.sh`, "
            "open http://localhost:6080/vnc.html, log in again, and press Enter in the terminal.")
