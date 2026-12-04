"""Interleaved ABBA driver: abba.py LABEL N_BLOCKS runner.sh code_refresh A=root B=root [C=root ...]

Each block runs the trees in order then reverse (A B B A). Each run is an
independent process. Loadavg is recorded before each run.
"""
import json
import os
import subprocess
import sys
import time

label = sys.argv[1]
blocks = int(sys.argv[2])
runner = sys.argv[3]
code_refresh = sys.argv[4]
trees = [arg.split("=", 1) for arg in sys.argv[5:]]
base = os.path.join(os.environ.get("AB_OUT", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")), label)
os.makedirs(base, exist_ok=True)
log = open(os.path.join(base, "runs.jsonl"), "a")
seq = 0
for block in range(blocks):
    order = trees if block % 2 == 0 else list(reversed(trees))
    order = order + list(reversed(order))
    for name, root in order:
        seq += 1
        load = subprocess.run(["sysctl", "-n", "vm.loadavg"], capture_output=True, text=True).stdout.strip()
        out = os.path.join(base, "%s_%04d.json" % (name, seq))
        t0 = time.time()
        proc = subprocess.run(["bash", runner, root, out, code_refresh], capture_output=True, text=True)
        rec = {"seq": seq, "tree": name, "load": load, "code": proc.returncode, "wall": time.time() - t0}
        if os.path.exists(out):
            with open(out) as fh:
                rec["rows"] = json.load(fh)["rows"]
        else:
            rec["err"] = proc.stderr[-500:]
        log.write(json.dumps(rec) + "\n")
        log.flush()
