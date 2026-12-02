"""Local updates to an individual Vflat curve from recent candidate efforts."""
from bisect import bisect_right
import math

import numpy as np

from . import speed_duration

VERSION = "local-training-v1"
DAYS = 60
BASE_WEIGHT = 10.
RADIUS = math.log(1.5)


def fit(base, groups, tests):
    """Limit the influence of nearby eligible efforts to one vote per day."""
    test_refs = {t.get("activity_ref") for t in tests if t.get("activity_ref")}
    manual_dates = {t.get("day") for t in tests if t.get("source") == "MANUAL"}
    by_day = {}
    for group in groups:
        day = group["day"]
        if group["activity_ref"] in test_refs or day in manual_dates:
            continue
        for p in group["points"]:
            if p["status"] != "CANDIDATE":
                continue
            by_time = by_day.setdefault(day, {})
            t, residual = p["duration_s"], p["speed_kmh"] / p["reference_kmh"] - 1
            by_time[t] = max(residual, by_time.get(t, -math.inf))
    if not by_day:
        return None
    samples = [(i, t, residual) for i, day in enumerate(sorted(by_day))
               for t, residual in sorted(by_day[day].items())]
    days, durations, residuals = np.asarray(samples).T
    days = days.astype(int)
    log_times = np.log(durations)
    n_days = len(by_day)

    def local(t):
        x = log_times - math.log(t)
        kernel = np.maximum(0., 1. - (np.abs(x) / RADIUS)**3)**3
        total = np.bincount(days, weights=kernel, minlength=n_days)
        peak = np.zeros(n_days)
        np.maximum.at(peak, days, kernel)
        # Multiple nearby points share one day's weight in the local fit.
        w = kernel * (peak / np.where(total > 0, total, 1.))[days]
        weight = float(peak.sum())
        if weight < 1e-10:
            return 0.
        mean = float(w @ residuals / weight)
        inside = w > 1e-10
        if np.count_nonzero(peak > 1e-10) >= 2 and np.min(x[inside]) < 0 < np.max(x[inside]):
            center = float(w @ x / weight)
            variance = float(w @ ((x - center)**2))
            if variance > 1e-8 * weight:
                slope = float(w @ ((x-center) * (residuals-mean))) / variance
                mean = float(np.clip(mean - slope * center, residuals[inside].min(), residuals[inside].max()))
        return math.log1p(max(0., mean) * weight / (BASE_WEIGHT + weight))

    # The evaluation grid includes observed durations and exact support boundaries.
    lo, hi = base.times[0], base.times[-1]
    times = set(np.geomspace(lo, hi, 145)) | set(base.times)
    for t in set(durations):
        times.update((max(lo, t / 1.5), t, min(hi, t * 1.5)))
    times = sorted(times)
    change = [local(t) for t in times]
    speeds = [base.speed(t) for t in times]
    # Limit increases in log gain by the baseline's drop in log speed,
    # and decreases by its rise in log distance. Both inverses stay unique.
    for i in range(1, len(times)):
        available = max(0., math.log(speeds[i-1] / speeds[i]))
        change[i] = min(change[i], change[i-1] + .95 * available)
    for i in reversed(range(len(times)-1)):
        available = max(0., math.log(times[i+1]*speeds[i+1] / (times[i]*speeds[i])))
        change[i] = min(change[i], change[i+1] + .95 * available)
    return {"version": VERSION, "window_days": DAYS, "base_weight": BASE_WEIGHT,
            "duration_radius_ratio": 1.5, "days": n_days, "point_count": len(samples),
            "knots": [[float(t), c] for t, c in zip(times, change)] if max(change) > 1e-10 else []}


class Curve:
    def __init__(self, base, result):
        self.base = base
        self.times, self.gains = map(tuple, zip(*result["knots"]))
        self._x = tuple(map(math.log, self.times))
        self.base_speeds = tuple(base.speed(t) for t in self.times)
        self.speeds = tuple(v * math.exp(g) for v, g in zip(self.base_speeds, self.gains))
        self.model_version = getattr(base, "model_version", speed_duration.VERSION) + "+" + VERSION

    def __getattr__(self, name):
        return getattr(self.base, name)

    def _gain(self, t, v):
        i = min(len(self.times)-2, max(0, bisect_right(self.times, t)-1))
        a, b = self.gains[i:i+2]
        if a == b:
            return a, 0., True
        v0, v1 = self.base_speeds[i:i+2]
        t0, t1 = self.times[i:i+2]
        rising = b > a
        span = math.log(v0/v1) if rising else math.log(t1*v1/(t0*v0))
        step = math.log(v0/v) if rising else math.log(t*v/(t0*v0))
        rate = (b-a)/span if span > 0 else 0.
        return a + rate*step, rate, rising

    def speed(self, t):
        v = self.base.speed(t)
        gain, _, _ = self._gain(t, v)
        return v * math.exp(gain)

    def distance(self, t):
        return t*self.speed(t)

    def log_slope(self, t):
        v = self.base.speed(t)
        s = self.base.log_slope(t)
        _, rate, rising = self._gain(t, v)
        return s + rate * (-s if rising else 1+s)

    def inverse(self, value, *, distance=False):
        return speed_duration.Curve.inverse(self, value, distance=distance)


def apply(base, result):
    if base is None or not result or not result.get("knots"):
        return base
    return Curve(speed_duration.with_ten_second_tail(base), result)
