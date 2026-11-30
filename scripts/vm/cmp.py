import os, sys, json
sys.path.insert(0, "/app")
os.environ["TRACINGINSIGHTS_DIR"]="/data/ti"
from api.session.runtime import fastf1
from api.session import tracinginsights as ti
out = {}
for rnd, st in [(1,"R"),(1,"Q"),(10,"R")]:
    try:
        f = fastf1.get_session(2022, rnd, st); 
        import api.session.tracinginsights as t
        real = f._real; real.load()
        ft = ti.open_session(2022, rnd, st, str(real.event["EventName"]))
        a, b = real.laps, ft.laps
        fa = a.groupby("Driver")["LapTime"].min(); fb = b.groupby("Driver")["LapTime"].min()
        d = (fa - fb).dropna().abs().dt.total_seconds()
        ca = a.groupby("Driver").size(); cb = b.groupby("Driver").size()
        out[f"{rnd}{st}"] = dict(event=str(real.event["EventName"]), ti_event=ft._event_dir, laps_ff1=len(a), laps_ti=len(b),
            drivers=(a["Driver"].nunique(), b["Driver"].nunique()), lapcount_equal_drivers=int((ca==cb.reindex(ca.index)).sum()),
            best_lap_max_diff_s=round(float(d.max()),3), best_lap_median_diff_s=round(float(d.median()),4),
            weather=(len(real.weather_data), len(ft.weather_data), round(float(real.weather_data.AirTemp.mean()),2), round(float(ft.weather_data.AirTemp.mean()),2)),
            rcm=(len(real.race_control_messages), len(ft.race_control_messages)),
            winner=(real.results.sort_values("Position").iloc[0]["Abbreviation"], ft.results.iloc[0]["Abbreviation"]),
            total_laps=(getattr(real,"total_laps",None), ft.total_laps))
        v = a.pick_drivers("VER").pick_fastest(); w = b.pick_drivers("VER").pick_fastest()
        out[f"{rnd}{st}"]["ver_fastest"] = (str(v["LapTime"]), str(w["LapTime"]), int(v["LapNumber"]), int(w["LapNumber"]))
        ca_=v.get_car_data().add_distance(); cb_=w.get_car_data().add_distance()
        out[f"{rnd}{st}"]["ver_fastest_tel"] = dict(points=(len(ca_),len(cb_)), vmax=(float(ca_.Speed.max()), float(cb_.Speed.max())), dist_end=(round(float(ca_.Distance.max()),0), round(float(cb_.Distance.max()),0)))
    except Exception as e:
        import traceback; out[f"{rnd}{st}"]=repr(e)+" "+traceback.format_exc()[-400:]
print(json.dumps(out, indent=1, default=str))
