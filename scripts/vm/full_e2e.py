"""Full API end-to-end check. usage: python3 full_e2e.py BASE KEY"""
import json, sys, time, urllib.request, urllib.error
B, K = sys.argv[1], sys.argv[2]
R = []
def call(path, method="GET", body=None, key=K, expect=(200,), check=None, timeout=180, sse=False):
    for attempt in range(6):
        time.sleep(1.2)
        req = urllib.request.Request(B + path, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={**({"X-API-Key": key} if key else {}), "Content-Type": "application/json"})
        t = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                code, raw, src = r.status, r.read(), r.headers.get("X-Data-Source")
        except urllib.error.HTTPError as e:
            code, raw, src = e.code, e.read(), e.headers.get("X-Data-Source")
        except Exception as e:
            code, raw, src = 0, str(e).encode(), None
        if code == 429: time.sleep(10); continue
        if code == 202 and 202 not in expect: time.sleep(15); continue   # async build: poll
        break
    note = ""
    ok = code in expect
    if ok and check and not sse:
        try:
            d = json.loads(raw)
            note = check(d) or ""
            if note.startswith("FAIL"): ok = False
        except Exception as e:
            ok, note = False, f"FAIL check: {e}"
    if sse:
        txt = raw.decode(errors="replace")
        ok = ok and "event: done" in txt and "citations" in txt
        note = "done+citations" if ok else txt[-200:]
    R.append((ok, code, round(time.time()-t, 2), path, src or "", note))
    print(("PASS" if ok else "FAIL"), code, f"{time.time()-t:.2f}s", path, src or "", note, flush=True)

rows = lambda k: (lambda d: f"{len(d.get(k) or [])} rows" if d.get(k) else "FAIL empty "+k)
nofail = lambda d: "FAIL body says failed" if isinstance(d, dict) and d.get("status") == "failed" else ""

# auth
call("/api/races/2026/", key=None, expect=(401,)); call("/api/races/2026/", key="00000000-0000-0000-0000-000000000000", expect=(401,))
call("/api/auth/me/", check=lambda d: d["tier"])
# schedule, standings
call("/api/races/2026/", check=lambda d: f"{len(d['races'])} races; R16={d['races'][15]['name']}; R22={d['races'][21]['name']}")
call("/api/races/2026/22/", check=nofail)
call("/api/drivers/2026/", check=lambda d: f"leader {d['drivers'][0]['driver_name']} {d['drivers'][0]['points']}")
call("/api/constructors/2026/", check=lambda d: f"leader {d['constructors'][0]['constructor_name']} {d['constructors'][0]['points']}")
call("/api/drivers/VER/career/", check=nofail); call("/api/drivers/ANT/2026/", check=nofail)
call("/api/drivers/search/?q=ver&year=2026", check=nofail); call("/api/drivers/search-by-name/?q=hamilton", check=nofail)
# results across seasons
for y, r in ((2026, 22), (2026, 21), (2026, 16), (2025, 5), (2024, 8)):
    call(f"/api/races/{y}/{r}/results/", check=lambda d: "FAIL incomplete" if not d.get("data") or all((x.get('points') or 0)==0 for x in d["data"]) else f"P1 {d['data'][0]['driver_name']}, {len(d['data'])} rows")
    call(f"/api/races/{y}/{r}/qualifying/", check=rows("data"))
call("/api/races/2025/2/sprint/", check=nofail); call("/api/races/2025/2/sprint-shootout/", check=nofail)
for s in ("FP1", "FP2", "FP3"): call(f"/api/races/2025/5/practice/{s}/", check=rows("data"))
# analysis
for y, r in ((2026, 22), (2025, 5), (2019, 5)):
    A = f"/api/analysis/races/{y}/{r}"
    for p in ("laps/", "stints/", "pace/", "tyre-strategy/", "sector-analysis/"): call(f"{A}/{p}", check=nofail)
    call(f"{A}/telemetry/?driver=VER&lap=10", check=nofail)
    call(f"{A}/telemetry/overlay/?driver_a=VER&driver_b=HAM&lap=10", check=nofail)
    call(f"{A}/telemetry/summary/", check=nofail)
    call(f"{A}/track-map/", check=nofail)
    call(f"{A}/mini-sectors/?drivers=VER,HAM", check=nofail)
    call(f"{A}/telemetry/delta/?ref=VER&cmp=HAM", check=nofail)
call("/api/analysis/races/2024/8/track-map/", check=nofail)
# unified
for p in ("weather", "pit-stops", "incidents", "positions", "drs", "track-status"):
    call(f"/api/unified/races/2025/5/{p}/", check=nofail); call(f"/api/unified/races/2026/22/{p}/", check=nofail)
call("/api/unified/races/2025/5/full-session/?include=weather,pit_stops,incidents,positions,drs,track_status", check=nofail)
# chaos
for p in ("races/2026/22/", "races/2026/22/drivers/", "races/2026/22/laps/", "races/2025/5/", "circuits/", "circuits/summary/",
          "circuits/jeddah/history/", "drivers/ANT/profile/", "model/"):
    call(f"/api/chaos/{p}", check=nofail)
# assistant (streams SSE)
call("/api/assistant/ask/", method="POST", body={"question": "How many engines may a driver use in a season under the 2026 sporting regulations?", "year": 2026}, sse=True, timeout=240)
# docs
for p in ("/api/docs/", "/api/redoc/", "/api/schema/"): call(p, key=None, check=None)
fails = [x for x in R if not x[0]]
print(f"\n{len(R)-len(fails)} of {len(R)} passed")
for f in fails: print("FAILED:", f)
