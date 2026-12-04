import json, sys
a = json.load(open(sys.argv[1])); b = json.load(open(sys.argv[2]))
for name in a:
    fa, fb = a[name]["funcs"], b[name]["funcs"]
    print("== %s total calls C=%d D=%d (%+d)" % (name, a[name]["total_calls"], b[name]["total_calls"], b[name]["total_calls"] - a[name]["total_calls"]))
    keys = set(fa) | set(fb)
    diffs = []
    for k in keys:
        ca = fa.get(k, [0, 0, 0])[0]; cb = fb.get(k, [0, 0, 0])[0]
        if ca != cb:
            diffs.append((cb - ca, k, ca, cb))
    diffs.sort(key=lambda d: -abs(d[0]))
    for d in diffs[:int(sys.argv[3]) if len(sys.argv) > 3 else 15]:
        print("  %+7d  C=%7d D=%7d  %s" % (d[0], d[2], d[3], d[1][-110:]))
