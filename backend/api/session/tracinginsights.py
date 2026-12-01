"""TracingInsights provider: serves sessions from the TracingInsights JSON files.

FastF1 stays the primary source. This module is only used when TRACINGINSIGHTS_DIR is set
(see `api/session/runtime.py`) and FastF1 has no usable data for a session (or when
TRACINGINSIGHTS_MODE=prefer). It exposes the part of the FastF1 session API the backend reads:
laps, results, weather_data, race_control_messages, track_status, session_info, get_driver,
get_circuit_info, and on laps pick_driver(s), pick_fastest, get_car_data, get_telemetry, add_distance.

Layout read: <DIR>/<year>/<Event name>/<Session name>/{<DRIVER>/laptimes.json, <DRIVER>/<lap>_tel.json,
session_laptimes.json, weather.json, rcm.json, drivers.json, corners.json, session_info.json}.
Field mapping and known gaps: docs/v2/TRACINGINSIGHTS.md.
"""
from __future__ import annotations

import json
import os
from datetime import timedelta
from functools import cached_property
from pathlib import Path

import numpy as np
import pandas as pd

SOURCE = "tracinginsights"

# Source that last served each (year, round); read by api.middleware_source. Loads can run in other
# threads, so this is a plain dict, not a context variable.
sources_used: dict = {}


def note_source(name: str, year=None, gp=None) -> None:
    if year is not None and str(gp).isdigit():
        sources_used[(int(year), int(gp))] = name


# FastF1 identifier -> candidate TracingInsights session folder names
SESSION_DIRS = {
    "R": ["Race"],
    "Q": ["Qualifying"],
    "FP1": ["Practice 1"],
    "FP2": ["Practice 2"],
    "FP3": ["Practice 3"],
    "S": ["Sprint"],
    "SQ": ["Sprint Qualifying", "Sprint Shootout"],
}
SESSION_NAMES = {"R": "Race", "Q": "Qualifying", "FP1": "Practice 1", "FP2": "Practice 2",
                 "FP3": "Practice 3", "S": "Sprint", "SQ": "Sprint Qualifying"}

LAP_COLUMNS = {
    "time": "LapTime", "lap": "LapNumber", "compound": "Compound", "stint": "Stint",
    "s1": "Sector1Time", "s2": "Sector2Time", "s3": "Sector3Time", "life": "TyreLife",
    "pos": "Position", "status": "TrackStatus", "pb": "IsPersonalBest", "sesT": "Time",
    "drv": "Driver", "dNum": "DriverNumber", "pout": "PitOutTime", "pin": "PitInTime",
    "s1T": "Sector1SessionTime", "s2T": "Sector2SessionTime", "s3T": "Sector3SessionTime",
    "vi1": "SpeedI1", "vi2": "SpeedI2", "vfl": "SpeedFL", "vst": "SpeedST", "fresh": "FreshTyre",
    "team": "Team", "lST": "LapStartTime", "lSD": "LapStartDate", "del": "Deleted",
    "delR": "DeletedReason", "ff1G": "FastF1Generated", "iacc": "IsAccurate",
}
TIMEDELTA_COLS = ["LapTime", "Sector1Time", "Sector2Time", "Sector3Time", "Time", "PitOutTime", "PitInTime",
                  "Sector1SessionTime", "Sector2SessionTime", "Sector3SessionTime", "LapStartTime"]
NUMERIC_COLS = ["LapNumber", "Stint", "TyreLife", "Position", "SpeedI1", "SpeedI2", "SpeedFL", "SpeedST"]
TEL_COLUMNS = {"rpm": "RPM", "speed": "Speed", "gear": "nGear", "throttle": "Throttle", "brake": "Brake",
               "drs": "DRS", "distance": "Distance", "rel_distance": "RelativeDistance",
               "x": "X", "y": "Y", "z": "Z"}


def data_dir() -> Path | None:
    value = os.environ.get("TRACINGINSIGHTS_DIR")
    return Path(value) if value else None


def mode() -> str:
    """off (no TracingInsights) | fallback (default when a dir is set) | prefer (use it first)."""
    if data_dir() is None:
        return "off"
    return "prefer" if os.environ.get("TRACINGINSIGHTS_MODE", "fallback").lower() == "prefer" else "fallback"


def _read(path: Path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _num(values):
    return pd.to_numeric(pd.Series(values).replace("None", np.nan), errors="coerce")


def _td(values):
    return pd.to_timedelta(_num(values), unit="s")


def list_events(year: int) -> list[str]:
    root = data_dir()
    base = root / str(year) if root else None
    if not base or not base.is_dir():
        return []
    # an event folder holds session folders that hold session_laptimes.json (skips cache/, images/ ...)
    return sorted(p.name for p in base.iterdir() if p.is_dir() and any(p.glob("*/session_laptimes.json")))


def _first_date(year: int, event: str):
    """Date of the event's first session with data (for chronological round order)."""
    base = data_dir() / str(year) / event
    dates = []
    for sess in base.iterdir():
        info = sess / "session_info.json"
        if info.is_file():
            try:
                dates.append(_read(info).get("t0_date") or "")
            except (OSError, ValueError):
                pass
    return min(dates) if dates else ""


def event_for_round(year: int, round_number: int) -> str | None:
    """Round -> event folder: chronological order of the non-testing events."""
    events = [e for e in list_events(year) if "test" not in e.lower()]
    events.sort(key=lambda e: _first_date(year, e))
    return events[round_number - 1] if 1 <= round_number <= len(events) else None


def resolve_event(year: int, gp) -> str | None:
    """`gp` is a round number or an event name (as FastF1's get_session accepts)."""
    events = list_events(year)
    if isinstance(gp, (int, np.integer)) or str(gp).isdigit():
        return event_for_round(year, int(gp))
    wanted = str(gp).lower().strip()
    for event in events:
        if event.lower() == wanted or wanted in event.lower() or event.lower().replace(" grand prix", "") == wanted:
            return event
    return None


def available(year: int, gp, identifier: str, event_name: str | None = None) -> Path | None:
    """Session folder when TracingInsights has laps for it, else None."""
    if data_dir() is None:
        return None
    event = None
    if event_name and (data_dir() / str(year) / event_name).is_dir():
        event = event_name
    event = event or resolve_event(year, gp)
    if not event:
        return None
    for name in SESSION_DIRS.get(str(identifier).upper(), []):
        folder = data_dir() / str(year) / event / name
        if (folder / "session_laptimes.json").is_file():
            return folder
    return None


class Telemetry(pd.DataFrame):
    @property
    def _constructor(self):
        return Telemetry

    def add_distance(self, drs_off_value=None):  # Distance is already in the files
        return self.copy()

    def add_relative_distance(self, drs_off_value=None):
        return self.copy()

    def merge_channels(self, other, **_):
        return self.copy()


class Lap(pd.Series):
    _metadata = ["session"]

    @property
    def _constructor(self):
        return Lap

    def _tel(self, with_position: bool) -> Telemetry:
        folder = self.session.folder / str(self["Driver"]) / f"{int(self['LapNumber'])}_tel.json"
        if not folder.is_file():
            return Telemetry()
        tel = _read(folder)["tel"]
        frame = pd.DataFrame({new: pd.Series(tel[old]) for old, new in TEL_COLUMNS.items() if old in tel})
        for col in frame.columns:
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
        frame.insert(0, "Time", _td(tel["time"]))
        start = self["LapStartTime"] if pd.notna(self.get("LapStartTime")) else pd.Timedelta(0)
        frame.insert(1, "SessionTime", frame["Time"] + start)
        if "Brake" in frame:
            frame["Brake"] = frame["Brake"].fillna(0).astype(bool)
        if not with_position:
            frame = frame.drop(columns=[c for c in ("X", "Y", "Z") if c in frame])
        return Telemetry(frame)

    def get_car_data(self, **_):
        return self._tel(False)

    def get_telemetry(self, **_):
        return self._tel(True)

    def get_pos_data(self, **_):
        return self._tel(True)[["Time", "SessionTime", "X", "Y", "Z"]]


class Laps(pd.DataFrame):
    _metadata = ["session"]

    @property
    def _constructor(self):
        return Laps

    @property
    def _constructor_sliced(self):
        return Lap

    def _with_session(self, frame):
        frame.session = self.session
        return frame

    def pick_drivers(self, identifiers):
        ids = [identifiers] if isinstance(identifiers, (str, int)) else list(identifiers)
        ids = {str(i) for i in ids}
        return self._with_session(self[self["Driver"].isin(ids) | self["DriverNumber"].astype(str).isin(ids)])

    pick_driver = pick_drivers

    def pick_fastest(self, only_by_time=False):
        valid = self[self["LapTime"].notna()]
        if not only_by_time and "IsPersonalBest" in valid:
            best = valid[valid["IsPersonalBest"].astype(bool)]
            valid = best if not best.empty else valid
        if valid.empty:
            return Lap(index=self.columns, dtype=object)
        row = valid.loc[valid["LapTime"].idxmin()]
        row.session = self.session
        return row

    def pick_quicklaps(self, threshold=1.07):
        fast = self["LapTime"].min()
        return self._with_session(self[self["LapTime"] <= fast * threshold])

    def pick_accurate(self):
        return self._with_session(self[self["IsAccurate"].astype(bool)]) if "IsAccurate" in self else self


class _Circuit:
    def __init__(self, corners: pd.DataFrame, rotation: float):
        self.corners = corners
        self.rotation = rotation


class TISession:
    """Duck-typed stand-in for fastf1.core.Session, filled from TracingInsights files."""

    data_source = SOURCE

    def __init__(self, year: int, event_dir: str, identifier: str, folder: Path, round_number: int | None = None):
        self.year = year
        self.identifier = str(identifier).upper()
        self.folder = folder
        self.name = SESSION_NAMES.get(self.identifier, folder.name)
        self._event_dir = event_dir
        self._round = round_number

    def load(self, **_kwargs):  # everything is read lazily
        return None

    @cached_property
    def _info(self) -> dict:
        path = self.folder / "session_info.json"
        return _read(path) if path.is_file() else {}

    @cached_property
    def session_info(self) -> dict:
        return self._info.get("session_info", {})

    @cached_property
    def t0_date(self):
        value = self._info.get("t0_date")
        return pd.Timestamp(value) if value else pd.NaT

    @property
    def date(self):
        return self.t0_date

    @property
    def total_laps(self):
        return self._info.get("total_laps")

    @cached_property
    def event(self) -> pd.Series:
        meeting = self.session_info.get("Meeting", {})
        country = meeting.get("Country", {}).get("Name")
        return pd.Series({
            "RoundNumber": self._round if self._round is not None else event_for_round_index(self.year, self._event_dir),
            "EventName": meeting.get("Name") or self._event_dir,
            "OfficialEventName": meeting.get("OfficialName"),
            "Location": meeting.get("Location"),
            "Country": country,
            "EventDate": self.t0_date,
        })

    @cached_property
    def laps(self) -> Laps:
        data = _read(self.folder / "session_laptimes.json")
        frame = pd.DataFrame({new: pd.Series(data[old]) for old, new in LAP_COLUMNS.items() if old in data})
        for col in TIMEDELTA_COLS:
            if col in frame:
                frame[col] = _td(frame[col])
        for col in NUMERIC_COLS:
            if col in frame:
                frame[col] = _num(frame[col])
        for col in ("Compound", "Team", "DriverNumber", "TrackStatus", "Driver", "DeletedReason"):
            if col in frame:
                frame[col] = frame[col].replace("None", np.nan)
        if "LapStartDate" in frame:
            frame["LapStartDate"] = pd.to_datetime(frame["LapStartDate"].replace("None", np.nan), errors="coerce")
        laps = Laps(frame)
        laps.session = self
        return laps

    @cached_property
    def _drivers(self) -> list[dict]:
        path = self.folder / "drivers.json"
        return _read(path).get("drivers", []) if path.is_file() else []

    def get_driver(self, identifier) -> pd.Series:
        ident = str(identifier)
        for d in self._drivers:
            if ident in (d.get("driver"), d.get("dn")):
                return pd.Series({
                    "Abbreviation": d.get("driver"), "DriverNumber": d.get("dn"), "FirstName": d.get("fn"),
                    "LastName": d.get("ln"), "FullName": f"{d.get('fn', '')} {d.get('ln', '')}".strip(),
                    "BroadcastName": f"{(d.get('fn') or ' ')[0]} {str(d.get('ln', '')).upper()}",
                    "TeamName": d.get("team"), "TeamColor": d.get("tc"), "HeadshotUrl": d.get("url"),
                })
        raise ValueError(f"Invalid driver identifier '{identifier}'")

    @cached_property
    def results(self) -> pd.DataFrame:
        laps = self.laps
        rows = []
        for d in self._drivers:
            mine = laps[laps["Driver"] == d["driver"]]
            last = mine.sort_values("LapNumber").iloc[-1] if not mine.empty else None
            info = self.get_driver(d["driver"])
            rows.append({
                "DriverNumber": info["DriverNumber"], "BroadcastName": info["BroadcastName"],
                "Abbreviation": info["Abbreviation"], "TeamName": info["TeamName"], "TeamColor": info["TeamColor"],
                "FirstName": info["FirstName"], "LastName": info["LastName"], "FullName": info["FullName"],
                "Position": last["Position"] if last is not None else np.nan,
                "ClassifiedPosition": np.nan, "GridPosition": np.nan, "Time": pd.NaT, "Status": np.nan,
                "Points": np.nan, "Laps": float(len(mine)),
            })
        frame = pd.DataFrame(rows)
        return frame.sort_values("Position", na_position="last").reset_index(drop=True) if not frame.empty else frame

    @cached_property
    def weather_data(self) -> pd.DataFrame:
        path = self.folder / "weather.json"
        if not path.is_file():
            return pd.DataFrame()
        data = _read(path)
        names = {"wAT": "AirTemp", "wH": "Humidity", "wP": "Pressure", "wR": "Rainfall", "wTT": "TrackTemp",
                 "wWD": "WindDirection", "wWS": "WindSpeed"}
        frame = pd.DataFrame({new: pd.Series(data[old]) for old, new in names.items() if old in data})
        for col in frame.columns:
            frame[col] = frame[col].astype(bool) if col == "Rainfall" else pd.to_numeric(frame[col], errors="coerce")
        frame.insert(0, "Time", _td(data["wT"]) if "wT" in data else pd.to_timedelta(np.arange(len(frame)) * 60, unit="s"))
        return frame

    @cached_property
    def race_control_messages(self) -> pd.DataFrame:
        path = self.folder / "rcm.json"
        if not path.is_file():
            return pd.DataFrame()
        data = _read(path)
        names = {"time": "Time", "cat": "Category", "msg": "Message", "status": "Status", "flag": "Flag",
                 "scope": "Scope", "sector": "Sector", "dNum": "RacingNumber", "lap": "Lap"}
        frame = pd.DataFrame({new: pd.Series(data[old]) for old, new in names.items() if old in data})
        frame["Time"] = pd.to_datetime(frame["Time"], errors="coerce")
        return frame.replace("None", np.nan)

    @cached_property
    def track_status(self) -> pd.DataFrame:
        ts = self._info.get("track_status") or {}
        if not ts:
            return pd.DataFrame(columns=["Time", "Status", "Message"])
        return pd.DataFrame({"Time": _td(ts["Time"]), "Status": ts["Status"], "Message": ts["Message"]})

    def get_circuit_info(self):
        path = self.folder / "corners.json"
        if not path.is_file():
            return None
        data = _read(path)
        corners = pd.DataFrame({
            "X": data.get("X"), "Y": data.get("Y"), "Number": data.get("CornerNumber"),
            "Letter": data.get("CornerLetter"), "Angle": data.get("Angle"), "Distance": data.get("Distance"),
        })
        return _Circuit(corners, float(data.get("Rotation") or 0.0))


def event_for_round_index(year: int, event_dir: str):
    events = [e for e in list_events(year) if "test" not in e.lower()]
    events.sort(key=lambda e: _first_date(year, e))
    return events.index(event_dir) + 1 if event_dir in events else None


def open_session(year: int, gp, identifier: str, event_name: str | None = None) -> TISession | None:
    folder = available(year, gp, identifier, event_name)
    if folder is None:
        return None
    rnd = int(gp) if (isinstance(gp, (int, np.integer)) or str(gp).isdigit()) else None
    return TISession(year, folder.parent.name, identifier, folder, rnd)


def _has_rows(value) -> bool:
    """dict (car/position data per driver) or DataFrame (weather, messages) holding something."""
    if value is None:
        return False
    return not value.empty if hasattr(value, "empty") else bool(value)


class FallbackSession:
    """Wraps a FastF1 session (or None); switches to TracingInsights when FastF1 has no usable data."""

    def __init__(self, real, year, gp, identifier):
        self.__dict__.update(_real=real, _year=year, _gp=gp, _identifier=identifier, _active=real, data_source="fastf1")

    def _event_name(self):
        try:
            return str(self._real.event["EventName"])
        except Exception:  # noqa: BLE001
            return None

    def _switch(self) -> bool:
        session = open_session(self._year, self._gp, self._identifier, self._event_name())
        if session is None:
            return False
        self.__dict__.update(_active=session, data_source=SOURCE)
        note_source(SOURCE, self._year, self._gp)
        return True

    def load(self, **kwargs):
        if mode() == "prefer" and self._switch():
            return None
        try:
            if self._real is None:
                raise RuntimeError("FastF1 has no such session")
            self._real.load(**kwargs)
            note_source("fastf1", self._year, self._gp)
            if kwargs.get("laps", True):
                laps = self._real.laps
                if laps is None or len(laps) == 0:
                    raise RuntimeError("FastF1 returned no laps")
            # Laps but a requested stream missing (the live feed now needs an F1 login): use TracingInsights if it has the race.
            wanted = {"telemetry": ("_car_data", "_pos_data"), "weather": ("_weather_data",),
                      "messages": ("_race_control_messages",)}
            if any(kwargs.get(flag, True) and not all(_has_rows(getattr(self._real, a, None)) for a in attrs)
                   for flag, attrs in wanted.items()):
                self._switch()
        except Exception:  # any FastF1 failure may be covered by TracingInsights
            if self._switch():
                return None
            raise
        return None

    def __getattr__(self, name):
        active = self.__dict__["_active"]
        if active is None:
            raise AttributeError(name)
        return getattr(active, name)


def wrap_get_session(real_get_session):
    def get_session(year, gp, identifier=None, **kwargs):
        if mode() == "off":
            return real_get_session(year, gp, identifier, **kwargs)
        try:
            real = real_get_session(year, gp, identifier, **kwargs)
        except Exception:  # noqa: BLE001
            if available(year, gp, identifier) is None:
                raise
            real = None
        return FallbackSession(real, year, gp, identifier)

    return get_session
