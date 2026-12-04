"""Paired, interleaved `open / raw Qt build` probe for a ChoreBoy (AppRun) lease.

Evidence tool for the choreboy_live lane. It reuses the production perf harness
pieces (reference form, raw_qt, FormSession.open + Realizer.build as in
`_time_realizer_build`) and does not change product code. Timing definition is
the harness's: process CPU time (`time.process_time`), gc disabled in the
clock, cleanup outside the clock. Wall time is recorded too.

Usage (inside AppRun, repo root = --root):
  AppRun -c "import sys,runpy; sys.argv=['p','--root',R,'--out',O,'--pairs','40','--warmup','8']; runpy.run_path(P, run_name='__main__')"
"""
from __future__ import annotations

import argparse
import cProfile
import gc
import importlib
import json
import os
import pstats
import random
import statistics
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def pct(values, fraction):
    # same shape as tests.form_builder.perf.stats.percentile (linear interpolation)
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = fraction * (len(ordered) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def boot_ci(num, den, stat, iters=10000, seed=7):
    rng = random.Random(seed)
    n = len(num)
    out = []
    for _ in range(iters):
        idx = [rng.randrange(n) for _ in range(n)]
        a = [num[i] for i in idx]
        b = [den[i] for i in idx]
        out.append(stat(a) / stat(b))
    out.sort()
    return out[int(0.025 * iters)], out[int(0.975 * iters) - 1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--pairs", type=int, default=40)
    ap.add_argument("--warmup", type=int, default=8)
    ap.add_argument("--profile-runs", type=int, default=8)
    ap.add_argument("--label", default="")
    args = ap.parse_args()
    sys.path.insert(0, args.root)
    os.chdir(args.root)

    from tests.form_builder.perf import raw_qt
    from tests.form_builder.perf.reference import reference_form

    realize = importlib.import_module("app.features.form_builder.qtside.realize")
    session_mod = importlib.import_module("app.features.form_builder.engine.session")
    forms = importlib.import_module("app.features.form_builder.engine.project.forms")
    form = reference_form(300, 1505)
    xml = form.xml

    scope = forms.FormScope(
        kind="project", ui_path="/tmp/forms/speed_form.ui", project_root="/tmp",
        generated_path="/tmp/forms/ui_speed_form.py", window_path="/tmp/forms/speed_form_window.py",
        module_name="forms.ui_speed_form", window_module_name="forms.speed_form_window",
    )
    held = []

    def open_once():
        session = session_mod.FormSession.open(xml, path="/tmp/cbcs-speed.ui", scope=scope)
        realizer = realize.Realizer(session)
        realizer.build()
        held.append(realizer)
        held.append(session)

    def open_cleanup():
        while held:
            d = getattr(held.pop(), "dispose", None)
            if d is not None:
                d()

    wins = []

    def raw_once():
        wins.append(raw_qt.build_and_show(xml))

    def raw_cleanup():
        if wins:
            raw_qt.release(wins.pop())

    def timed(fn, cleanup):
        c0 = time.process_time()
        w0 = time.perf_counter()
        fn()
        c = time.process_time() - c0
        w = time.perf_counter() - w0
        cleanup()
        return c * 1000.0, w * 1000.0

    # cold first open (first call in a fresh process), documented separately
    cold_open = timed(open_once, open_cleanup)
    cold_raw = timed(raw_once, raw_cleanup)

    for _ in range(args.warmup):
        open_once(); open_cleanup(); raw_once(); raw_cleanup()

    rows = []
    gc.collect()
    gc.disable()
    try:
        for i in range(args.pairs):
            first_open = (i % 2 == 0)  # alternate order to cancel order bias
            if first_open:
                o = timed(open_once, open_cleanup)
                r = timed(raw_once, raw_cleanup)
            else:
                r = timed(raw_once, raw_cleanup)
                o = timed(open_once, open_cleanup)
            rows.append({"i": i, "open_first": first_open,
                         "open_cpu": o[0], "open_wall": o[1], "raw_cpu": r[0], "raw_wall": r[1]})
    finally:
        gc.enable()

    res = {"label": args.label, "root": args.root, "pairs": args.pairs, "warmup": args.warmup,
           "cold_first_open_cpu_wall_ms": cold_open, "cold_first_raw_cpu_wall_ms": cold_raw,
           "python": sys.version.split()[0]}
    try:
        res["nproc"] = len(os.sched_getaffinity(0))
        res["load"] = open("/proc/loadavg").read().split()[:3]
    except Exception as exc:  # AppArmor
        res["load_err"] = str(exc)
    for kind in ("cpu", "wall"):
        o = [r["open_" + kind] for r in rows]
        w = [r["raw_" + kind] for r in rows]
        pr = [a / b for a, b in zip(o, w) if b > 0]
        res[kind] = {
            "open_p50": pct(o, .5), "open_p95": pct(o, .95), "raw_p50": pct(w, .5), "raw_p95": pct(w, .95),
            "ratio_p95_of_p95": pct(o, .95) / pct(w, .95),
            "ratio_p95_ci95": boot_ci(o, w, lambda x: pct(x, .95)),
            "ratio_p50_of_p50": pct(o, .5) / pct(w, .5),
            "ratio_p50_ci95": boot_ci(o, w, lambda x: pct(x, .5)),
            "paired_ratio_median": statistics.median(pr),
            "paired_ratio_p95": pct(pr, .95),
            "paired_ratio_max": max(pr),
            "paired_over_1.5_count": sum(1 for x in pr if x > 1.5),
        }
    res["rows"] = rows

    # attribution: cProfile over several open_once, grouped by function
    prof = cProfile.Profile()
    for _ in range(args.profile_runs):
        prof.enable(); open_once(); prof.disable(); open_cleanup()
    st = pstats.Stats(prof)
    entries = []
    for (fn, ln, name), (cc, nc, tt, ct, _callers) in st.stats.items():
        entries.append((ct, tt, nc, "%s:%d(%s)" % (os.path.relpath(fn, args.root) if fn.startswith(args.root) else os.path.basename(fn), ln, name)))
    entries.sort(reverse=True)
    res["profile_runs"] = args.profile_runs
    res["profile_top_cum_ms_per_open"] = [
        {"fn": e[3], "cum_ms": e[0] * 1000.0 / args.profile_runs, "tot_ms": e[1] * 1000.0 / args.profile_runs,
         "calls": e[2] / args.profile_runs} for e in entries[:45]]
    entries.sort(key=lambda e: -e[1])
    res["profile_top_tottime_ms_per_open"] = [
        {"fn": e[3], "tot_ms": e[1] * 1000.0 / args.profile_runs, "calls": e[2] / args.profile_runs}
        for e in entries[:30]]

    # coarse phases, unprofiled (single-run timers around the public steps)
    ph = {"parse_read_ui": [], "session_ctor_publish": [], "realizer_ctor": [], "build": [], "raw_build_show": []}
    read_ui = importlib.import_module("app.features.form_builder.engine.ui4.reader").read_ui
    ids = importlib.import_module("app.features.form_builder.engine.ids")
    for _ in range(max(args.pairs, 20)):
        t = time.process_time(); read_ui(xml, allocator=ids.IdAllocator(), source_path="/tmp/cbcs-speed.ui")
        ph["parse_read_ui"].append((time.process_time() - t) * 1000.0)
        t = time.process_time(); s = session_mod.FormSession.open(xml, path="/tmp/cbcs-speed.ui", scope=scope)
        full_open = (time.process_time() - t) * 1000.0
        ph["session_ctor_publish"].append(full_open - ph["parse_read_ui"][-1])
        t = time.process_time(); rz = realize.Realizer(s)
        ph["realizer_ctor"].append((time.process_time() - t) * 1000.0)
        t = time.process_time(); rz.build()
        ph["build"].append((time.process_time() - t) * 1000.0)
        for x in (rz, s):
            d = getattr(x, "dispose", None)
            if d is not None:
                d()
    res["phase_cpu_ms_p50_p95"] = {k: [statistics.median(v), pct(v, .95)] for k, v in ph.items() if v}

    with open(args.out, "w") as fh:
        json.dump(res, fh, indent=1)
    print("DONE", args.label, json.dumps({k: res[k] for k in ("cpu", "wall")}, default=str)[:1500])
    sys.stdout.flush(); sys.stderr.flush()
    os._exit(0)


main()
