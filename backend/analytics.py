"""Bounded local evidence. No changes to the scored observations."""
import math

import numpy as np
from fastapi import HTTPException

from backend.schemas import AnalyticsSnapshot, AnalyticsPage, NumericSummary


def summarize(name, values, missing=0):
    raw = np.asarray(values, dtype=float)
    x = raw[np.isfinite(raw)].copy()
    x[x == 0] = 0.
    n = len(x)
    reasons = {}
    stats = dict(name=name, n=n, missing_count=missing, invalid_count=len(raw)-n,
                 bins=[], modes=[], mode_count=0, mode_frequency=0, modes_truncated=False,
                 outliers=[], outliers_truncated=False, zero_iqr=False, unavailable=reasons,
                 z_score=dict(status="insufficient", multiplier=3),
                 iqr_method=dict(status="insufficient", multiplier=1.5))

    def number(key, value):
        if math.isfinite(value):
            return float(value) or 0.
        reasons[key] = "overflow"
        return None

    def finish():
        for key in NumericSummary.model_fields:
            if stats.get(key) is None:
                reasons.setdefault(key, "empty" if not n else "insufficient")
        if not stats["modes"]:
            reasons["modes"] = "no_repeat" if n else "empty"
        return NumericSummary(**stats)

    if not n:
        return finish()
    unique, counts = np.unique(x, return_counts=True)
    freq = int(counts.max())
    if freq > 1:
        modes = unique[counts == freq]
        stats.update(modes=modes[:10].tolist(), mode_count=len(modes),
                     mode_frequency=freq, modes_truncated=len(modes)>10)
    lo, hi = float(unique[0]), float(unique[-1])
    # Exact binary scaling keeps the centered moments and endpoint arithmetic bounded.
    scale = math.ldexp(1., math.frexp(max(abs(lo), abs(hi)))[1]-1)
    y = x / scale
    center = math.fsum(y)/n
    delta = y - center
    delta -= delta.mean()
    stats.update(min=lo, max=hi, mean=number("mean", center*scale), range=number("range", hi-lo))
    with np.errstate(over="ignore", invalid="ignore"):
        qs = np.quantile(x, [.05,.25,.5,.75,.9,.95], method="linear")
        if not np.isfinite(qs).all():
            qs = np.quantile(y, [.05,.25,.5,.75,.9,.95], method="linear") * scale
    qs[qs == 0] = 0.
    stats.update(zip(("p05","p25","p50","p75","p90","p95"), qs.tolist()))
    q1, q3 = float(qs[1]), float(qs[3])
    stats.update(median=float(qs[2]), iqr=number("iqr", q3-q1), zero_iqr=q1==q3)
    if lo == hi:
        stats["bins"] = [dict(low=lo, high=hi, count=n, right_closed=True)]
    else:
        k = min(32, math.ceil(math.sqrt(n)))
        edges = np.linspace(lo/scale, hi/scale, k+1)*scale
        edges[0], edges[-1] = lo, hi
        edges = np.unique(np.clip(edges, lo, hi))
        hist = np.histogram(x, bins=edges)[0]
        stats["bins"] = [dict(low=float(a), high=float(b), count=int(c), right_closed=i==len(hist)-1)
                         for i,(a,b,c) in enumerate(zip(edges,edges[1:],hist))]
    if n < 2:
        return finish()

    def method(key, low, high, below, above):
        count = int(below.sum()+above.sum())
        stats[key].update(status="evaluated", lower=number(key+".lower", low),
                          upper=number(key+".upper", high), below=int(below.sum()),
                          above=int(above.sum()), count=count, percentage=100*count/n)
        return below | above

    low, high = q1-1.5*(q3-q1), q3+1.5*(q3-q1)
    flags = method("iqr_method", low, high, x<low, x>high)
    inner = x[~flags]
    points, amounts = np.unique(x[flags], return_counts=True)
    indices = range(len(points)) if len(points)<=32 else [*range(16), *range(-16,0)]
    stats.update(whisker_low=float(inner.min()), whisker_high=float(inner.max()),
                 outliers=[dict(value=float(points[i]), count=int(amounts[i])) for i in indices],
                 outliers_truncated=len(points)>32)
    if lo == hi:
        stats.update(variance=0., std_dev=0.)
        stats["z_score"]["status"] = "constant"
        reasons.update(skewness="constant", excess_kurtosis="constant", intersection_count="constant")
    else:
        m2 = float(np.mean(delta**2))
        sd = math.sqrt(m2*n/(n-1))
        actual = sd*scale
        stats.update(std_dev=number("std_dev", actual), variance=number("variance", actual*actual))
        for key in ("std_dev","variance"):
            if stats[key] == 0:
                stats[key] = None
                reasons[key] = "overflow"
        standardized = delta / math.sqrt(m2)
        if n>=3:
            stats["skewness"] = math.sqrt(n*(n-1))/(n-2)*float(np.mean(standardized**3))
        if n>=4:
            stats["excess_kurtosis"] = (n-1)/((n-2)*(n-3))*((n+1)*(float(np.mean(standardized**4))-3)+6)
        z = delta/sd
        extreme = method("z_score", (center-3*sd)*scale, (center+3*sd)*scale, z < -3, z > 3)
        stats["intersection_count"] = int((flags & extreme).sum())
        flags |= extreme
    stats.update(union_count=int(flags.sum()), union_percentage=100*int(flags.sum())/n)
    return finish()


def snapshot(df, columns):
    from backend.profiler import is_missing_series, parse_numeric_series
    n = len(df)
    size = min(64,n)
    bands = [dict(first_row=i*n//size+1, last_row=(i+1)*n//size) for i in range(size)]
    counts, numeric = [], []
    for col in columns:
        series = df[col["name"]]
        mask = is_missing_series(series)
        prefix = np.r_[0, mask.to_numpy(dtype=int).cumsum()]
        counts.append([int(prefix[b["last_row"]]-prefix[b["first_row"]-1]) for b in bands])
        if col["inferred_type"] == "numeric":
            numeric.append(summarize(col["name"], parse_numeric_series(series[~mask]), int(mask.sum())))
    return AnalyticsSnapshot(analytics_version="1", row_count=n, columns=columns, numeric=numeric,
                             bands=bands, missing_counts=counts)


def page(raw, offset, limit):
    try:
        data = AnalyticsSnapshot.model_validate_json(raw or "null")
    except ValueError as exc:
        raise HTTPException(409, "Statistics unavailable for this snapshot. Create a new score.") from exc
    end = offset+limit
    cols = data.columns[offset:end]
    names = {c.name for c in cols}
    return AnalyticsPage(analytics_version=data.analytics_version, row_count=data.row_count,
                         columns=cols, bands=data.bands, missing_counts=data.missing_counts[offset:end],
                         numeric=[item for item in data.numeric if item.name in names],
                         offset=offset, total_columns=len(data.columns), next_offset=end if end<len(data.columns) else None)
