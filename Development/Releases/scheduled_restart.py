"""Christmas go-live restart (2026-12-07, Allen: "ideally it's scheduled, i wont be around", "can this not happen
through the cloud?").

The published build carries Shared.ChristmasRelease with LIVE_ENABLED = true and LIVE_AT: a server that starts at or
after LIVE_AT runs the Christmas update, an earlier one stays off for its whole life. This script restarts every server
(closeAllVersions) just after LIVE_AT so all players land in servers that have it. Runners:
- GitHub Actions, .github/workflows/christmas-restart.yml (cloud, primary, 21:05 UTC)
- Windows Task Scheduler on Allen's PC, "Create Swords - Christmas go-live restart" (backup, 4:45 PM EST)

Safety:
- only acts inside [LIVE_AT + 30 s, LIVE_AT + 6 h]; earlier it waits (up to 1 h), later it does nothing
- first asks the place itself (Open Cloud Luau execution) whether its ChristmasRelease has this LIVE_AT; if not (the
  scheduled build was never published / saved), it does not restart
- restarts at most once across all runners: the marker is a DataStore entry in the game (ScheduledRelease /
  christmas2026), written after a successful restart and checked before
- renames the game to TITLE (the root place's name is the game's title) just before the restart, only when the place
  check passed; idempotent, so a later runner retries it if it failed (2026-12-07, Allen: "Yes, add title")
- the API key comes from the ROBLOX_API_KEY environment variable (a GitHub secret in the cloud) and is never printed

  python -I scheduled_restart.py            # the real run
  python -I scheduled_restart.py --check    # place check + marker read only, any time; never restarts
  python -I scheduled_restart.py --test 1796000000   # the whole run against the private test copy "create swords"
                                                     # (universe 10771581195) with that go-live time; never the live game
"""
import json, os, sys, time, urllib.request, urllib.error, urllib.parse
from datetime import datetime, timezone

UNIVERSE = "10769630190"   # Create Swords! (group game)
PLACE = "93453899201090"
LIVE_AT = 1797022800       # Fri 2026-12-11 21:00 UTC (4 PM EST) = Shared.ChristmasRelease.LIVE_AT = Shared.Christmas.STARTS
WINDOW = 6 * 3600
MARK_STORE, MARK_KEY = "ScheduledRelease", "christmas2026"
TITLE = "[🎄CHRISTMAS] Create Swords!"   # was "[UPD3] Create Swords!"
if "--test" in sys.argv:  # test copy (2026-12-07, Allen: "how do we test that this works, but not on our live game")
    UNIVERSE, PLACE = "10771581195", "134592579197772"
    LIVE_AT = int(sys.argv[sys.argv.index("--test") + 1])
    MARK_KEY = f"test{LIVE_AT}"
HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "christmas_restart.log")
API = "https://apis.roblox.com"


def log(msg):
    line = f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC  {msg}"
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8", newline="\n") as f:
            f.write(line + "\n")
    except OSError:
        pass


def call(method, path, body=None):
    key = os.environ.get("ROBLOX_API_KEY")
    if not key:
        raise RuntimeError("ROBLOX_API_KEY is not set")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"x-api-key": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        return e.code, {"error": e.read()[:400].decode("utf-8", "replace")}


MARK_PATH = f"/cloud/v2/universes/{UNIVERSE}/data-stores/{MARK_STORE}/entries"


def already_restarted():
    """True / False from the shared marker; None when it can't be read."""
    st, r = call("GET", f"{MARK_PATH}/{MARK_KEY}")
    if st == 200:
        log(f"marker: restarted already ({json.dumps(r.get('value'))[:80]})")
        return True
    if st == 404:
        return False
    log(f"marker: read HTTP {st} {r.get('error', '')[:200]}")
    return None


def mark_restarted():
    st, r = call("POST", f"{MARK_PATH}?id={urllib.parse.quote(MARK_KEY)}",
                 {"value": {"at": datetime.now(timezone.utc).isoformat(), "by": os.environ.get("RUNNER", "pc")}})
    log(f"marker: write HTTP {st}")


CHECK_LUAU = """
local shared = game:GetService("ReplicatedStorage"):FindFirstChild("Shared")
local flag = shared and shared:FindFirstChild("ChristmasRelease")
if not flag then return false, nil end
local m = require(flag)
return m.LIVE_ENABLED == true, m.LIVE_AT
"""


def place_is_scheduled():
    """True when the place's ChristmasRelease is the scheduled build for LIVE_AT."""
    for attempt in range(4):
        st, task = call("POST", f"/cloud/v2/universes/{UNIVERSE}/places/{PLACE}/luau-execution-session-tasks",
                        {"script": CHECK_LUAU, "timeout": "60s"})
        if st == 200 and task.get("path"):
            break
        log(f"check: create task HTTP {st} {task.get('error', '')[:200]}")
        time.sleep(20 * (attempt + 1))
    else:
        return None
    for _ in range(40):
        time.sleep(5)
        st, t = call("GET", "/cloud/v2/" + task["path"])
        state = t.get("state")
        if state == "COMPLETE":
            res = (t.get("output") or {}).get("results") or []
            log(f"check: place says LIVE_ENABLED={res[0] if res else None}, LIVE_AT={res[1] if len(res) > 1 else None}")
            return len(res) > 1 and res[0] is True and res[1] == LIVE_AT
        if state in ("FAILED", "CANCELLED"):
            log(f"check: task {state} {json.dumps(t.get('error'))[:300]}")
            return None
    log("check: task timed out")
    return None


def ensure_title():
    """Rename the root place (= the game's title) to TITLE. True when it has that title afterwards."""
    path = f"/cloud/v2/universes/{UNIVERSE}/places/{PLACE}"
    for attempt in range(4):
        st, r = call("GET", path)
        if st == 200 and r.get("displayName") == TITLE:
            log("title: already set")
            return True
        st, r = call("PATCH", path + "?updateMask=displayName", {"displayName": TITLE})
        log(f"title: rename HTTP {st} {r.get('error', '')[:200]}")
        if st == 200:
            return True
        time.sleep(20 * (attempt + 1))  # 409 = the place is open in Team Create; wait it out a little
    log("title: NOT renamed; set it by hand on the Creator Dashboard")
    return False


def main():
    if "--check" in sys.argv:
        ok = place_is_scheduled()
        done = already_restarted()
        st, r = call("GET", f"/cloud/v2/universes/{UNIVERSE}/places/{PLACE}")
        log(f"check only: scheduled build in place = {ok}, restarted already = {done}, "
            f"title now = {r.get('displayName')!a} (will be {TITLE!a})")
        return 0 if done is not None and ok is not None else 1
    now = time.time()
    if now < LIVE_AT + 30:
        wait = LIVE_AT + 30 - now
        if wait > 3600:
            log(f"too early ({wait / 3600:.1f} h before go-live); nothing to do")
            return 0
        log(f"waiting {wait:.0f} s for go-live")
        time.sleep(wait)
    if time.time() > LIVE_AT + WINDOW:
        log("more than 6 h after go-live; not restarting (servers have turned over by now)")
        return 0
    done = already_restarted()
    if done is True:
        ensure_title()  # the runner that restarted already checked the place
        return 0
    if done is None:
        log("NOT restarting: can't read the marker, so another runner may have restarted already")
        return 1
    ok = place_is_scheduled()
    if ok is not True:
        log(f"NOT restarting: the place's ChristmasRelease isn't the scheduled build (check = {ok})")
        return 1
    ensure_title()
    for attempt in range(5):
        st, r = call("POST", f"/cloud/v2/universes/{UNIVERSE}:restartServers",
                     {"closeAllVersions": True, "bleedOffServers": False})
        log(f"restartServers HTTP {st} {json.dumps(r)[:300]}")
        if st == 200:
            mark_restarted()
            log("done: every server restarted; new servers start with Christmas on")
            return 0
        time.sleep(30 * (attempt + 1))
    log("FAILED to restart; servers started after go-live still have Christmas, older ones get it as they close")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # keep the reason in the log
        log(f"error: {type(e).__name__}: {e}")
        sys.exit(1)
