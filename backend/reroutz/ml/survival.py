"""
A predicted survival curve, S(t) = P(incident still blocking the road after t minutes).

The clearance model gives S at the ends of its time intervals; this class
interpolates between them (linearly, the same way the model's quantiles do)
and answers the questions the planner asks:

  at(t)               how likely is the road still blocked t minutes from now?
  given_elapsed(a)    the same curve for an incident that started a minutes ago
                      (S(a + t) / S(a), the usual conditional survival)
  quantile(q)         minutes until a share q of incidents like this have cleared
  mean(horizon)       expected minutes until clearance (area under the curve),
                      optionally only counting the next `horizon` minutes
"""

from __future__ import annotations

from bisect import bisect_right
from typing import List, Sequence, Tuple


class SurvivalCurve:
    def __init__(self, points: Sequence[Tuple[float, float]]):
        pts = sorted((float(t), float(s)) for t, s in points)
        if not pts or pts[0][0] > 0:
            pts.insert(0, (0.0, 1.0))
        self.t = [p[0] for p in pts]
        self.s = [min(1.0, max(0.0, p[1])) for p in pts]

    @classmethod
    def from_model(cls, edges: Sequence[float], surv_row: Sequence[float]) -> "SurvivalCurve":
        """Curve from the model's interval edges and S at the end of each interval."""
        return cls([(0.0, 1.0)] + list(zip(edges[1:], surv_row)))

    def points(self) -> List[List[float]]:
        return [[round(t, 1), round(s, 4)] for t, s in zip(self.t, self.s)]

    def at(self, minutes: float) -> float:
        if minutes <= 0:
            return 1.0
        if minutes >= self.t[-1]:
            return self.s[-1]
        i = bisect_right(self.t, minutes) - 1
        t0, t1, s0, s1 = self.t[i], self.t[i + 1], self.s[i], self.s[i + 1]
        return s0 + (s1 - s0) * (minutes - t0) / (t1 - t0)

    def given_elapsed(self, minutes: float) -> "SurvivalCurve":
        if minutes <= 0:
            return self
        base = self.at(minutes)
        if base <= 1e-9:
            # the model thinks this should be over; keep the shape of its tail
            base = 1e-9
        later = [(t - minutes, s / base) for t, s in zip(self.t, self.s) if t > minutes]
        return SurvivalCurve([(0.0, 1.0)] + later)

    def reaches(self, q: float) -> bool:
        """Whether a share q of incidents like this clear within the curve's range (a week)."""
        return self.s[-1] <= 1.0 - q

    def quantile(self, q: float) -> float:
        level = 1.0 - q
        for i in range(1, len(self.t)):
            if self.s[i] <= level:
                s0, s1 = self.s[i - 1], self.s[i]
                frac = (s0 - level) / max(s0 - s1, 1e-12)
                return self.t[i - 1] + frac * (self.t[i] - self.t[i - 1])
        return self.t[-1]

    def mean(self, horizon: float | None = None) -> float:
        ts, ss = self.t, self.s
        if horizon is not None and horizon < ts[-1]:
            keep = [i for i, t in enumerate(ts) if t < horizon]
            ts = [ts[i] for i in keep] + [horizon]
            ss = [ss[i] for i in keep] + [self.at(horizon)]
        return sum((ss[i] + ss[i + 1]) / 2 * (ts[i + 1] - ts[i]) for i in range(len(ts) - 1))
