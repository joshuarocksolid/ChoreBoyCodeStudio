import json, glob, sys, random, statistics
sys.path.insert(0, "/Users/local/Projects/ChoreBoyCodeStudio-wt-dplus-cb")
def pct(v, f):
    s = sorted(v); p = f*(len(s)-1); lo = int(p); hi = min(lo+1, len(s)-1); return s[lo]+(s[hi]-s[lo])*(p-lo)
def ci(num, den, stat, it=10000, seed=3):
    r = random.Random(seed); n = len(num); out = []
    for _ in range(it):
        ix = [r.randrange(n) for _ in range(n)]
        out.append(stat([num[i] for i in ix]) / stat([den[i] for i in ix]))
    out.sort(); return out[int(.025*it)], out[int(.975*it)-1]
base = sys.argv[1]
for tree in ("dplus", "baseC"):
    runs = [json.load(open("%s/%s_r%d.json" % (base, tree, r))) for r in (1, 2, 3)]
    for kind in ("cpu", "wall"):
        o = [x["open_"+kind] for r in runs for x in r["rows"]]
        w = [x["raw_"+kind] for r in runs for x in r["rows"]]
        pr = [a/b for a, b in zip(o, w)]
        print(tree, kind, "n=%d" % len(o),
              "open p50 %.1f p95 %.1f | raw p50 %.1f p95 %.1f" % (pct(o,.5), pct(o,.95), pct(w,.5), pct(w,.95)),
              "| p95/p95 %.3f CI[%.3f,%.3f]" % ((pct(o,.95)/pct(w,.95),)+ci(o,w,lambda x:pct(x,.95))),
              "| p50/p50 %.3f CI[%.3f,%.3f]" % ((pct(o,.5)/pct(w,.5),)+ci(o,w,lambda x:pct(x,.5))),
              "| paired med %.3f frac>1.5 %.2f" % (statistics.median(pr), sum(1 for x in pr if x > 1.5)/len(pr)))
    print(tree, "per-run cpu p95/p95:", ["%.2f" % r["cpu"]["ratio_p95_of_p95"] for r in runs], "p50/p50:", ["%.2f" % r["cpu"]["ratio_p50_of_p50"] for r in runs])
    print(tree, "cold first open cpu/wall", [r["cold_first_open_cpu_wall_ms"] for r in runs][:1], "cold raw", [r["cold_first_raw_cpu_wall_ms"] for r in runs][:1])
    ph = {}
    for r in runs:
        for k, v in r["phase_cpu_ms_p50_p95"].items(): ph.setdefault(k, []).append(v[0])
    print(tree, "phase p50 ms (avg of runs):", {k: round(sum(v)/len(v), 2) for k, v in ph.items()})
# paired comparison D+ vs C open times (Mann-Whitney-ish via bootstrap of median diff)
od = [x["open_cpu"] for r in range(1,4) for x in json.load(open("%s/dplus_r%d.json" % (base, r)))["rows"]]
oc = [x["open_cpu"] for r in range(1,4) for x in json.load(open("%s/baseC_r%d.json" % (base, r)))["rows"]]
rd = [x["raw_cpu"] for r in range(1,4) for x in json.load(open("%s/dplus_r%d.json" % (base, r)))["rows"]]
rc = [x["raw_cpu"] for r in range(1,4) for x in json.load(open("%s/baseC_r%d.json" % (base, r)))["rows"]]
rg = random.Random(5); diffs = []
for _ in range(10000):
    a = [od[rg.randrange(len(od))] for _ in od]; b = [oc[rg.randrange(len(oc))] for _ in oc]
    diffs.append(statistics.median(a) - statistics.median(b))
diffs.sort(); print("D+ minus C open cpu median diff ms: %.2f CI[%.2f,%.2f]" % (statistics.median(od)-statistics.median(oc), diffs[250], diffs[9749]))
print("raw p50 D+ %.1f C %.1f" % (statistics.median(rd), statistics.median(rc)))
for tree in ("dplus", "baseC"):
    r = json.load(open("%s/%s_r2.json" % (base, tree)))
    print(tree, "TOP cumulative per open (ms):")
    for e in r["profile_top_cum_ms_per_open"][:24]: print("  %7.2f %7.2f %6.0f %s" % (e["cum_ms"], e["tot_ms"], e["calls"], e["fn"][:110]))
    print(tree, "TOP tottime:")
    for e in r["profile_top_tottime_ms_per_open"][:12]: print("  %7.2f %6.0f %s" % (e["tot_ms"], e["calls"], e["fn"][:110]))
