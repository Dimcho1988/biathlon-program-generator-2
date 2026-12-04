"""A single weighted log-duration trend of observed deviations from baseline Vflat."""
from bisect import bisect_right
import math

import numpy as np

from . import speed_duration
from .sport_heart_rate import sport_key

VERSION = "global-training-log-trend-reserve-cap3-v5"
DAYS = 60
BASE_WEIGHT = 10.
TAIL_RATIO = 1.7
SCAN_DURATIONS = (15, 20, 30, 60, 90, 120, 180, 360, 720, 1200, 1800, 2700, 3600, 5400, 7200)


PROTECTED_DURATIONS = frozenset({2700, 3600})


def supports_training_adjustment(sport):
    from vflat_b65.sports import is_running, is_snow_ski

    return is_running(sport) or is_snow_ski(sport) or sport_key(sport) in {"rollerski", "rollerskiing"}


def _activity_representatives(points):
    if len(points) <= 3:
        return points
    ranked = sorted(points, key=lambda p: (p["duration_s"], -p["speed_kmh"]/p["reference_kmh"]))
    short, long = ranked[0], ranked[-1]
    midpoint = (math.log(short["duration_s"]) + math.log(long["duration_s"])) / 2.
    central = ranked[1:-1]
    rare = [p for p in central if p["duration_s"] in PROTECTED_DURATIONS
            and p["duration_s"] not in (short["duration_s"], long["duration_s"])]
    middle = max(rare, key=lambda p: p["duration_s"]) if rare else min(
        central, key=lambda p: (abs(math.log(p["duration_s"]) - midpoint), -p["speed_kmh"]/p["reference_kmh"]))
    return [short, middle, long]


def _cluster(group):
    """Connected half-open recording intervals; touching efforts are separate."""
    clusters = []
    end = -1
    for (start, stop, duration), point in sorted(group.items()):
        if start >= end:
            clusters.append({})
            end = stop
        else:
            end = max(end, stop)
        points = clusters[-1]
        if duration not in points or point["speed_kmh"] > points[duration]["speed_kmh"]:
            points[duration] = point
    return clusters


class Evidence:
    def __init__(self, groups, tests, *, mark_representatives=False):
        test_refs = {t.get("activity_ref") for t in tests if t.get("activity_ref")}
        manual_dates = {t.get("day") for t in tests if t.get("source") == "MANUAL"}
        sessions = {}
        for group in groups:
            day, ref = group["day"], group["activity_ref"]
            if ref in test_refs or day in manual_dates:
                continue
            for point in group["points"]:
                if point["status"] == "CANDIDATE":
                    windows = sessions.setdefault((day, ref), {})
                    key = (point["start_s"], point["end_s"], point["duration_s"])
                    if key not in windows or point["speed_kmh"] > windows[key]["speed_kmh"]:
                        windows[key] = point
        self.days = sorted({day for day, _ in sessions})
        day_index = {day: i for i, day in enumerate(self.days)}
        self.clusters = []
        self.durations = set()
        self.point_count = sum(map(len, sessions.values()))
        self.samples = []
        anchors = np.log(SCAN_DURATIONS)
        boundaries = (anchors[:-1]+anchors[1:])/2.
        for (day, _), windows in sorted(sessions.items()):
            activity_points = []
            for points in _cluster(windows):
                self.clusters.append(points)
                lengths = sorted(points)
                x = np.log(lengths)
                bands = np.searchsorted(boundaries, x)
                effective_lengths = dict.fromkeys(lengths)
                for band in np.unique(bands):
                    indices = np.flatnonzero(bands == band)
                    best = indices[np.argmin(np.abs(x[indices]-anchors[band]))]
                    p = points[lengths[best]]
                    # Select by the recording first. Only the representative
                    # moves to its estimated same-distance performance.
                    activity_points.append(p)
                    effective_lengths[lengths[best]] = p.get("estimated_duration_s", p["duration_s"])
                self.durations.update(t if effective is None else effective for t, effective in effective_lengths.items())
            # The cap affects the fit; the original evidence extent still sets the taper.
            for p in _activity_representatives(activity_points):
                if mark_representatives:
                    p["training_representative"] = True
                t = p.get("estimated_duration_s", p["duration_s"])
                speed = p.get("estimated_speed_kmh", p["speed_kmh"])
                reference = p.get("estimated_reference_kmh", p["reference_kmh"])
                self.samples.append((day_index[day], math.log(t), speed/reference-1))

    def weighted_representatives(self):
        days, x, y = np.asarray(self.samples).T
        days = days.astype(int)
        w = 1./np.bincount(days)[days]
        return x, y, w

    def global_line(self):
        x, y, w = self.weighted_representatives()
        total = len(self.days)
        center = (w*x).sum()/total
        mean = (w*y).sum()/total
        variance = (w*(x-center)**2).sum()
        slope = (w*(x-center)*(y-mean)).sum()/variance if variance>1e-10*total else 0.
        shrink = total/(BASE_WEIGHT+total)
        return center, mean*shrink, slope*shrink

def fit(base, groups, tests, *, mark_representatives=False):
    evidence = Evidence(groups, tests, mark_representatives=mark_representatives)
    if not evidence.days:
        return None
    d, D = min(evidence.durations), max(evidence.durations)
    xmin, xmax = math.log(d), math.log(D)
    left, right = d/TAIL_RATIO, D*TAIL_RATIO
    lo, hi = base.times[0], base.times[-1]
    times = set(np.geomspace(lo,hi,145)) | set(base.times) | evidence.durations
    times = sorted(times | {max(lo,left), min(hi,right)})
    logt = np.log(times)
    inside = np.clip(logt, xmin, xmax)
    center, offset, slope = evidence.global_line()
    residual = np.maximum(0., offset+slope*(inside-center))
    # Raised-cosine taper in log time, anchored at the actual observed edges.
    progress = np.minimum(1., np.abs(logt-inside)/math.log(TAIL_RATIO))
    taper = (1.+np.cos(np.pi*progress))/2.
    change = np.log1p(residual*taper)
    change[(np.asarray(times)<=left)|(np.asarray(times)>=right)] = 0.
    return _result(base, times, change, evidence, d, D, left, right)


def _result(base, times, change, evidence, d, D, left_cut, right_cut):
    speeds = np.array([base.speed(t) for t in times])
    # Available log gains add over intervals. Limit the standard measured
    # durations first, then fit intermediate knots between these fixed values.
    # Otherwise a new nested window could pull down an exact 45-minute result
    # solely through its neighbouring shape constraint.
    rising = -.95*np.log(speeds)
    falling = .95*np.log(np.asarray(times)*speeds)
    protected = {t for t in SCAN_DURATIONS if t in evidence.durations}
    protected.update((times[0], times[-1], d, D, left_cut, right_cut))
    anchors = [i for i,t in enumerate(times) if t in protected]

    def limit(indices):
        for i,j in zip(indices, indices[1:]):
            change[j] = min(change[j], change[i]+max(0.,rising[j]-rising[i]))
        for i,j in zip(indices[-2::-1], indices[:0:-1]):
            change[i] = min(change[i], change[j]+max(0.,falling[j]-falling[i]))

    change = np.array(change, copy=True)
    limit(anchors)
    for endpoint, cutoff in ((d,left_cut),(D,right_cut)):
        side = np.asarray(times)<endpoint if cutoff<endpoint else np.asarray(times)>endpoint
        progress = np.minimum(1., np.abs(np.log(np.asarray(times)[side]/endpoint)/math.log(cutoff/endpoint)))
        taper = (1.+np.cos(np.pi*progress))/2.
        change[side] = np.log1p(np.expm1(change[times.index(endpoint)])*taper)
    for left,right in zip(anchors, anchors[1:]):
        sub = slice(left,right+1)
        # Keep both endpoints reachable before limiting the interior.
        floor = np.maximum(change[left]-(falling[sub]-falling[left]),
                           change[right]-(rising[right]-rising[sub]))
        change[sub] = np.maximum(change[sub], floor)
        limit(list(range(left,right+1)))
    return {"version": VERSION, "window_days": DAYS, "base_weight": BASE_WEIGHT,
            "tail_ratio": TAIL_RATIO,
            "observed_duration_s": [d, D], "days": len(evidence.days), "point_count": evidence.point_count, "fit_point_count": len(evidence.samples),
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
