#!/usr/bin/env python3
"""Opens WebEngage and the CRM in a visible browser on the server's virtual screen
(you see it at http://localhost:6080/vnc.html through the SSH tunnel). Log in to both.
Interactive: press Enter when done.  --wait: saves by itself once both are logged in (max 20 min).

While the CRM app is open it refreshes its own login token, so this script never calls the CRM
refresh itself until the app tab is closed (two refreshes at once make the CRM revoke the login)."""
import sys
import time

from neo.common import Browser, CRM, WE_ORIGIN, CRM_ORIGIN, WE_ACCOUNT, WebEngage

WAIT = "--wait" in sys.argv


def we_ok(br):
    try:
        WebEngage(br).check()
        return True
    except Exception:
        return False


def crm_cookie(br):
    return any(c["name"] == "refresh_token" for c in br.ctx.cookies(CRM_ORIGIN))


with Browser(headless=False) as br:
    p1 = br.ctx.pages[0] if br.ctx.pages else br.ctx.new_page()
    p1.goto(f"{WE_ORIGIN}/accounts/{WE_ACCOUNT}/emails/campaign-list/all", timeout=60000)
    p2 = br.ctx.new_page()
    p2.goto(CRM_ORIGIN, timeout=60000)
    if WAIT:
        print("waiting for logins…", flush=True)
        t0 = time.time()
        while time.time() - t0 < 1200:
            w = we_ok(br)
            for p in br.ctx.pages[2:]:
                p.close()
            # CRM: logged in once its app has left the login screen and holds a refresh token
            c = crm_cookie(br) and "login" not in (p2.url or "").lower()
            print({"WebEngage": w, "CRM": c}, flush=True)
            if w and c:
                time.sleep(10)  # let the CRM app finish its own startup refresh
                break
            time.sleep(15)
    else:
        print("\n>>> In your Mac browser open  http://localhost:6080/vnc.html  and click Connect.")
        print(">>> Log in to WebEngage (tab 1) and the CRM (tab 2), with email, password and OTP.")
        input(">>> When BOTH show your dashboard, come back here and press Enter... ")
    keep = br.ctx.new_page()  # the browser must keep one page open
    for p in list(br.ctx.pages):  # close the site apps before our own check
        if p is not keep:
            p.close()
    time.sleep(2)
    st = {"WebEngage": we_ok(br)}
    try:
        CRM(br).check()
        st["CRM"] = True
    except Exception:
        st["CRM"] = False
    br.save_state()
for k, v in st.items():
    print(f"  {k}: {'logged in ✓' if v else 'NOT logged in'}")
print("Login saved. ✓" if all(st.values()) else "Something is not logged in yet.")
