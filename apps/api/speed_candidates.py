"""Speed-duration evidence from observed, right-aligned one-second samples."""
from dataclasses import dataclass
from functools import lru_cache
import math

import numpy as np

from biathlon.training_curve import SCAN_DURATIONS as DURATIONS, minimum_candidate_duration
from vflat_b65.sports import is_nordic, supports_speed_load
from .device_laps import catalog_laps
from .speed_segments import finite

VERSION = "speed-candidates-v1"
MAX_ELAPSED = 216316  # Same bounded selection domain as the speed test editor.


@dataclass
class Block:
    clock: np.ndarray
    valid: np.ndarray  # Cumulative seconds
    area: np.ndarray   # Cumulative km/h * seconds
    recovery: np.ndarray  # Five-second average at each start, including known rest

    def averages(self, starts, duration, threshold):
        ends = starts + duration
        count = self.valid[ends] - self.valid[starts]
        total = self.area[ends] - self.area[starts]
        return np.divide(total, count, out=np.full(total.shape, -np.inf),
                         where=count * 100 >= threshold * duration)


def _runs(mask):
    return np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)


def _blocks(rows, nordic):
    if not rows:
        return []
    elapsed = max((r["elapsed_s"] for r in rows if finite(r.get("elapsed_s"))), default=0)
    if not 0 < elapsed <= MAX_ELAPSED:
        return []
    n = math.ceil(elapsed)
    speed = np.zeros(n)
    valid = np.zeros(n, dtype=bool)
    downhill = np.zeros(n, dtype=bool)
    rest = np.zeros(n, dtype=bool)
    for row in rows:
        end, dt = row.get("elapsed_s"), row.get("dt_s")
        # Only full, original-clock 1 Hz support supplies a measured second.
        if not finite(end) or not 1 <= end <= n or int(end) != end or dt != 1:
            continue
        i = int(end) - 1
        raw, v, grade = (row.get(k) for k in ("speed_raw_kmh", "vflat_b65_kmh", "grade_smoothed_pct"))
        rest[i] = row.get("load_status") == "REST" or raw == 0
        if rest[i] or not finite(grade):
            continue
        if nordic and grade < -3 and finite(raw) and raw > 0:
            downhill[i] = True
        elif not row.get("exclusion_reason") and finite(v) and v > 0 and not (nordic and grade < -3):
            speed[i], valid[i] = v, True

    breaks = [(a, b) for a, b in _runs(~(valid | downhill)) if b-a >= 60]
    blocks = []
    for lo, hi in zip([0]+[b for _, b in breaks], [a for a, _ in breaks]+[n]):
        clock = np.flatnonzero(~downhill[lo:hi]) + lo
        if len(clock) < 11:
            continue
        times = np.r_[0, np.cumsum(valid[clock])]
        area = np.r_[0., np.cumsum(speed[clock])]
        known = np.r_[0, np.cumsum(valid[clock] | rest[clock])]
        recovery = np.where((known[5:]-known[:-5] == 5) & (clock[4:]-clock[:-4] == 4),
                            (area[5:]-area[:-5])/5, np.inf)
        blocks.append(Block(clock, times, area, recovery))
    return blocks


def _record(block, i, t, v):
    return {"start_s": int(block.clock[i]), "end_s": int(block.clock[i+t-1])+1,
            "duration_s": t, "speed_kmh": float(v),
            "measured_duration_s": int(block.valid[i+t]-block.valid[i])}


def _best_window(blocks, t, threshold):
    trials = []
    best = None
    for block in blocks:
        if len(block.clock) < t:
            continue
        starts = np.arange(len(block.clock)-t+1)
        speeds = block.averages(starts, t, threshold)
        i = int(np.argmax(speeds))
        if np.isfinite(speeds[i]) and (best is None or speeds[i] > best[0]):
            best = (speeds[i], i, block)
        if t <= 30:
            trials.append((block, speeds))
    if best is None:
        return None
    speed, i, first = best
    point = _record(first, i, t, speed)
    if t > 30:
        return point
    # Two disjoint windows of one sustained effort are not a repetition.
    # Require a separate block or a measured five-second recovery dip
    # between windows, at least 5% slower than the weaker effort.
    second = None
    for block, speeds in trials:
        independent = speeds
        if block is first:
            dips = np.full(len(speeds), np.inf)
            before = i-t-4
            if before > 0:
                dips[:before] = np.minimum.accumulate(block.recovery[t:i-4][::-1])[::-1]
            after = i+t+5
            if after < len(speeds):
                dips[after:] = np.minimum.accumulate(block.recovery[i+t:len(speeds)-5])
            independent = np.where(dips < .95 * speeds, speeds, -np.inf)
        j = int(np.argmax(independent))
        if np.isfinite(independent[j]) and (second is None or independent[j] > second["speed_kmh"]):
            second = _record(block, j, t, independent[j])
    if second:
        point["repeat"] = second
    return point


def summarize(shadow, catalog):
    sport = catalog.get("sport")
    if not supports_speed_load(sport):
        return None
    nordic = is_nordic(sport)
    blocks = _blocks(shadow.get("speed_test_series"), nordic)
    threshold = 92 if nordic else 97
    laps, _ = catalog_laps(catalog)
    by_duration = {}
    for lap in laps:
        start, end = lap.get("start_time_s"), lap.get("end_time_s")
        if lap.get("intensity") == "RECOVERY" or not finite(start) or not finite(end) or end <= start:
            continue
        for block in blocks:
            i, j = block.clock.searchsorted([math.ceil(start), math.floor(end)])
            t = int(j-i)
            if not 11 <= t <= 43516:
                continue
            v = block.averages(np.array([i]), t, threshold)[0]
            if np.isfinite(v) and (t not in by_duration or v > by_duration[t]["speed_kmh"]):
                by_duration[t] = _record(block, i, t, v)
    # Keep the same summary schema so existing saved evidence stays usable.
    floor = minimum_candidate_duration(sport)
    scan_durations = set(DURATIONS) | ({floor} if floor else set())
    for t in sorted(scan_durations | {t for t in by_duration if t <= 30}):
        point = _best_window(blocks, t, threshold)
        if point:
            by_duration[t] = point
    return {"version": VERSION, "sport": sport, "points": list(by_duration.values())}


def offers(activities, sport, curve, *, retain_duration_evidence=False):
    if curve is None:
        return []
    @lru_cache(None)
    def reference(duration):
        try:
            return curve.speed(duration) * 3.6
        except ValueError:
            return None
    output = []
    for row in activities:
        summary = row.get("speed_candidate_summary") or {}
        if (row.get("sport") != sport or summary.get("sport") != sport or summary.get("version") != VERSION
                or not row.get("latest_shadow_run_key") or summary.get("run_key") != row["latest_shadow_run_key"]):
            continue
        options = []
        for p in summary["points"]:
            t = p["duration_s"]
            ref = reference(t)
            if not ref or p["speed_kmh"] < .95 * ref:
                continue
            repeated = p.get("repeat", {}).get("speed_kmh", 0) >= .95 * ref
            options.append({**p, "status": "OBSERVATION" if t <= 30 and not repeated else "CANDIDATE",
                            "reference_kmh": ref, "difference_percent": 100*(p["speed_kmh"]/ref-1),
                            "coverage_percent": 100*p["measured_duration_s"]/t})
        kept = []
        seen = set()
        for p in sorted(options, key=lambda x: (x["status"] == "CANDIDATE", x["difference_percent"]), reverse=True):
            if sport == "NordicSki" or retain_duration_evidence:
                key = (p["start_s"], p["end_s"], p["duration_s"])
                if key not in seen:
                    kept.append(p)
                    seen.add(key)
            elif all(p["end_s"] <= q["start_s"] or q["end_s"] <= p["start_s"] for q in kept):
                kept.append(p)
        if kept:
            output.append({"activity_ref": row["activity_ref"], "name": row.get("name") or sport,
                           "day": row["local_date"], "source_run_key": summary["run_key"], "points": kept})
    return sorted(output, key=lambda row: row["day"], reverse=True)
