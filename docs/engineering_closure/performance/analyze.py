"""analyze.py RUNS_JSONL A B [--field p50|p95] [--maxload X]

Per-process p50 (CPU ms) is one observation. Reports per tree median/p90,
delta of medians with 95% bootstrap CI, Hodges-Lehmann shift with CI,
and a two-sided Mann-Whitney U p-value (normal approx, tie-corrected).
"""
import json
import math
import random
import sys

path, a, b = sys.argv[1], sys.argv[2], sys.argv[3]
field = 0
maxload = None
if "--field" in sys.argv and sys.argv[sys.argv.index("--field") + 1] == "p95":
    field = 1
if "--maxload" in sys.argv:
    maxload = float(sys.argv[sys.argv.index("--maxload") + 1])

recs = [json.loads(line) for line in open(path) if line.strip()]
recs = [r for r in recs if "rows" in r]
if maxload is not None:
    recs = [r for r in recs if float(r["load"].strip("{} ").split()[0]) <= maxload]
points = []
for r in recs:
    for p in r["rows"]:
        if p not in points:
            points.append(p)


def pct(xs, q):
    xs = sorted(xs)
    if not xs:
        return float("nan")
    k = (len(xs) - 1) * q
    lo = math.floor(k)
    hi = math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def med(xs):
    return pct(xs, 0.5)


def mwu(x, y):
    allv = sorted([(v, 0) for v in x] + [(v, 1) for v in y])
    ranks = [0.0] * len(allv)
    i = 0
    ties = 0.0
    while i < len(allv):
        j = i
        while j + 1 < len(allv) and allv[j + 1][0] == allv[i][0]:
            j += 1
        r = (i + j) / 2.0 + 1
        t = j - i + 1
        ties += t ** 3 - t
        for k in range(i, j + 1):
            ranks[k] = r
        i = j + 1
    r1 = sum(ranks[k] for k in range(len(allv)) if allv[k][1] == 0)
    n1, n2 = len(x), len(y)
    u1 = r1 - n1 * (n1 + 1) / 2.0
    mu = n1 * n2 / 2.0
    n = n1 + n2
    sigma = math.sqrt(n1 * n2 / 12.0 * ((n + 1) - ties / (n * (n - 1))))
    z = (u1 - mu) / sigma if sigma else 0.0
    p = math.erfc(abs(z) / math.sqrt(2))
    return u1, p


def hl(x, y):
    return med([yy - xx for xx in x for yy in y])


rng = random.Random(7)
print("n per tree: %s=%d %s=%d  field=%s" % (
    a, sum(1 for r in recs if r["tree"] == a), b, sum(1 for r in recs if r["tree"] == b), "p95" if field else "p50"))
print("%-22s %9s %9s %9s %9s %9s %8s %-20s %9s %-20s %9s" % (
    "row", a + " med", a + " p90", b + " med", b + " p90", "d med", "d %", "95% CI d med", "HL", "95% CI HL", "MWU p"))
for p in points:
    x = [r["rows"][p][field] for r in recs if r["tree"] == a and p in r["rows"] and r["rows"][p][field] is not None]
    y = [r["rows"][p][field] for r in recs if r["tree"] == b and p in r["rows"] and r["rows"][p][field] is not None]
    if len(x) < 3 or len(y) < 3:
        continue
    d = med(y) - med(x)
    boots = []
    hls = []
    for _ in range(2000):
        xs = [rng.choice(x) for _ in x]
        ys = [rng.choice(y) for _ in y]
        boots.append(med(ys) - med(xs))
    for _ in range(400):
        xs = [rng.choice(x) for _ in x]
        ys = [rng.choice(y) for _ in y]
        hls.append(hl(xs, ys))
    _u, pv = mwu(x, y)
    print("%-22s %9.2f %9.2f %9.2f %9.2f %+9.2f %+7.1f%% [%+7.2f,%+7.2f] %+9.2f [%+7.2f,%+7.2f] %9.2g" % (
        p[:22], med(x), pct(x, 0.9), med(y), pct(y, 0.9), d, 100.0 * d / med(x),
        pct(boots, 0.025), pct(boots, 0.975), hl(x, y), pct(hls, 0.025), pct(hls, 0.975), pv))
loads = [float(r["load"].strip("{} ").split()[0]) for r in recs]
print("load1 min/med/max: %.1f/%.1f/%.1f" % (min(loads), med(loads), max(loads)))
