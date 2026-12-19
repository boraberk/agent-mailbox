"""Self-test for res.py: the queue rule (try_grant), the --vram limit, owner-only release/extend, the 24 h cap,
the `run` wrapper, and unlimited ram/vram (capacity 0).

Usage:  python res_selftest.py [<folder holding the res.py to test>]   (default: the folder of this file)
        -> prints one line per case and "all ok" (exit 0) or the failures.
Run it after any change to try_grant / needs / release / extend in res.py.
It sets AGENTS_ROOT to a fresh temporary folder before importing res.py, so every claim it makes goes to
<temp>/tools/res/claims.json; a live book is never touched. It writes <temp>/settings.json with fixed test
capacities (CAPS below), so the cases do not depend on the machine or on the built-in defaults. A second temp
root with ram 0 and vram 0 checks the unlimited case through the command line.
"""
import json, os, sys, tempfile

CAPS = {"cpu": 32, "gpu": 1, "ram": 44, "vram": 13.9, "vram_card": 15.9}   # test values, not a recommendation
TMP = tempfile.mkdtemp(prefix="res_selftest_")
with open(os.path.join(TMP, "settings.json"), "w", encoding="utf-8") as f:
    json.dump({"resources": CAPS}, f)
os.environ["AGENTS_ROOT"] = TMP                 # before importing res: its book and settings live under TMP
FOLDER = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, FOLDER)
import res  # noqa: E402

assert os.path.normcase(os.path.abspath(res.STATE)).startswith(os.path.normcase(os.path.abspath(TMP))), res.STATE
assert res.CAP == {"cpu": 32, "gpu": 1, "ram": 44, "vram": 13.9} and not res.UNLIMITED, res.CAP

n = 0


def entry(who, state, cpu=0, gpu=0, ram=0, cpu_min=None, vram=None):
    global n
    n += 1
    e = {"id": f"t{n}", "who": who, "state": state, "cpu": cpu, "gpu": gpu, "ram": ram}
    if cpu_min is not None:
        e["cpu_min"] = cpu_min
    if vram is not None:            # left out = an entry from an older res.py: gpu 1 books the whole share
        e["vram"] = vram
    return e


def share(who, state, g, cpu=1):    # a --vram G claim, as new_entry builds it
    return entry(who, state, cpu=cpu, gpu=0, vram=g)


def whole(who, state, cpu=1):       # a --gpu claim, as new_entry builds it
    return entry(who, state, cpu=cpu, gpu=1, vram=res.CAP["vram"])


def case(name, L, me, expect):
    got = res.try_grant(L + [me], me)
    ok = got == expect
    print(f"{'ok  ' if ok else 'FAIL'} {name}: granted={got} expected={expect}")
    return ok


results = [
    # a GPU waiter (cpu 4, ram 8) behind a held GPU must not stall CPU-only jobs while 31 threads are free
    case("cpu job passes a gpu waiter while cpu/ram are free",
         [entry("gpu-holder", "held", cpu=1, gpu=1, ram=4), entry("gpu-waiter", "wait", cpu=4, gpu=1, ram=8)],
         entry("cpu-job", "wait", cpu=8, cpu_min=4, ram=16), True),
    case("cpu job still waits behind an older cpu waiter that is short of cpu",
         [entry("big", "held", cpu=28), entry("older-cpu", "wait", cpu=8)],
         entry("cpu-job", "wait", cpu=8), False),
    case("gpu job (small cpu) passes a cpu-only queue",
         [entry("big", "held", cpu=30), entry("older-cpu", "wait", cpu=8)],
         entry("gpu-job", "wait", cpu=1, gpu=1, ram=4), True),
    case("backfill keeps the older waiter's cpu share free",
         [entry("cpu20", "held", cpu=20), entry("gpu-holder", "held", gpu=1, cpu=1),
          entry("gpu-waiter", "wait", cpu=10, gpu=1, ram=8)],
         entry("cpu-job", "wait", cpu=8), False),
    case("gpu job waits behind an older gpu waiter",
         [entry("gpu-holder", "held", gpu=1, cpu=1), entry("gpu-waiter", "wait", gpu=1, cpu=1)],
         entry("gpu-job", "wait", gpu=1, cpu=1), False),
    case("ram job waits behind an older waiter short of ram",
         [entry("ram40", "held", ram=40), entry("ram-waiter", "wait", ram=10)],
         entry("ram-job", "wait", ram=2), False),
    case("small cpu job is not held up by reservations",
         [entry("cpu30", "held", cpu=30), entry("older-cpu", "wait", cpu=8)],
         entry("tiny", "wait", cpu=2), True),
    case("plain grant on an empty book",
         [], entry("cpu-job", "wait", cpu=28, cpu_min=8, ram=20), True),
    # GPU memory shares; with the test CAPS 2 GB of the 15.9 GB card stay free (CAP vram 13.9)
    case("vram: share cap leaves 2 GB free",
         [], share("big", "wait", 14.0), False),
    case("vram: two shares fit side by side",
         [share("a", "held", 6)], share("b", "wait", 7.9), True),
    case("vram: share waits when the rest is too small",
         [share("a", "held", 6)], share("b", "wait", 8), False),
    case("vram: whole-card --gpu waits while a share is held",
         [share("a", "held", 2)], whole("g", "wait"), False),
    case("vram: share waits while a whole-card --gpu is held",
         [whole("g", "held")], share("a", "wait", 1), False),
    case("vram: old entry (gpu 1, no vram field) books the whole share",
         [entry("old", "held", gpu=1, cpu=1)], share("a", "wait", 1), False),
    case("vram: small share does not jump an older share waiter that is short",
         [share("a", "held", 10), share("older", "wait", 6)], share("b", "wait", 2), False),
    case("vram: cpu job passes a vram waiter",
         [share("a", "held", 10), share("older", "wait", 6)], entry("cpu-job", "wait", cpu=8), True),
    case("vram: share passes a cpu-only queue",
         [entry("big", "held", cpu=30), entry("older-cpu", "wait", cpu=8)], share("s", "wait", 4), True),
    case("vram: share fits when an older share waiter fits too (backfill)",
         [share("a", "held", 4), share("older", "wait", 4)], share("b", "wait", 4), True),
    case("vram: whole-card --gpu on an empty book",
         [], whole("g", "wait"), True),
]

# the command line: --vram over the share is refused, before any claim is made
import subprocess  # noqa: E402
r = subprocess.run([sys.executable, os.path.join(os.path.dirname(res.__file__), "res.py"), "claim", "--who", "selftest",
                    "--vram", "14", "--wait", "0"], capture_output=True, text=True)
ok = r.returncode != 0 and "more than" in (r.stderr + r.stdout)
print(f"{'ok  ' if ok else 'FAIL'} cli: --vram 14 refused (rc {r.returncode})")
results.append(ok)

# Owner-only release/extend and the 24 h cap. These make real claims, in the temp book under AGENTS_ROOT (= TMP;
# subprocesses inherit it).
import shutil, time  # noqa: E402
RES = os.path.join(os.path.dirname(res.__file__), "res.py")


def cli(*args):
    return subprocess.run([sys.executable, "-B", RES, *args], capture_output=True, text=True, env=dict(os.environ))


def book():
    try:
        with open(res.STATE, encoding="utf-8") as f: return {c["id"]: c for c in json.load(f)}
    except OSError: return {}


def check(name, ok, extra=""):
    print(f"{'ok  ' if ok else 'FAIL'} {name}{(' (' + extra + ')') if extra else ''}")
    results.append(bool(ok))


try:
    r = cli("claim", "--who", "owner-a", "--cpu", "1", "--minutes", "10", "--wait", "10")
    cid = r.stdout.strip(); u0 = book().get(cid, {}).get("until")
    check("own: claim made in the temp book", r.returncode == 0 and u0, f"rc {r.returncode}")
    r = cli("release", cid, "--who", "intruder-b")
    check("own: release <id> by another name refused", r.returncode == 2 and cid in book(), f"rc {r.returncode}")
    r = cli("release", cid)
    check("own: release <id> without --who refused", r.returncode == 2 and cid in book(), f"rc {r.returncode}")
    r = cli("extend", cid, "--who", "intruder-b", "--minutes", "600")
    check("own: extend <id> by another name refused", r.returncode == 2 and book()[cid]["until"] == u0, f"rc {r.returncode}")
    r = cli("extend", cid, "--minutes", "600")
    check("own: extend <id> without --who refused", r.returncode == 2 and book()[cid]["until"] == u0, f"rc {r.returncode}")
    r = cli("release", "--who", "intruder-b")
    check("own: release --who NAME leaves other names' claims", r.returncode == 0 and cid in book(), r.stdout.strip())
    r = cli("extend", cid, "--who", "owner-a", "--minutes", "30")
    u1 = book()[cid]["until"]
    check("own: extend by the owner works", r.returncode == 0 and "extended" in r.stdout and u1 > u0 + 60 * 15)
    r = cli("extend", cid, "--who", "owner-a", "--minutes", "525600")
    u2 = book()[cid]["until"]
    check("cap: extend --minutes 525600 cut to 1440 with a warning",
          r.returncode == 0 and "1440" in r.stderr and u2 <= time.time() + 1440 * 60 + 5 and u2 > time.time() + 1430 * 60,
          f"{(u2 - time.time()) / 60:.0f} min left")
    r = cli("claim", "--who", "owner-c", "--cpu", "1", "--minutes", "525600", "--wait", "10")
    cid2 = r.stdout.strip(); u3 = book().get(cid2, {}).get("until", 0)
    check("cap: claim --minutes 525600 cut to 1440 with a warning",
          r.returncode == 0 and "1440" in r.stderr and time.time() + 1430 * 60 < u3 <= time.time() + 1440 * 60 + 5,
          f"{(u3 - time.time()) / 60:.0f} min left")
    r = cli("release", cid, "--who", "owner-a")
    check("own: release <id> by the owner works", r.returncode == 0 and "released 1" in r.stdout and cid not in book())
    r = cli("release", "--who", "owner-c")
    check("own: release --who NAME releases that name's claims", "released 1" in r.stdout and cid2 not in book())
    # the run wrapper: the child sees its own claim in the book; after it ends the claim is gone
    child = ("import os,json,sys; L=json.load(open(sys.argv[1],encoding='utf-8')); "
             "sys.exit(0 if any(c['id']==os.environ['RES_ID'] and c['who']=='runner' for c in L) else 5)")
    r = cli("run", "--who", "runner", "--cpu", "1", "--wait", "10", "--", sys.executable, "-c", child,
            res.STATE)
    check("run: wrapper holds its claim and releases it at the end",
          r.returncode == 0 and not any(c["who"] == "runner" for c in book().values()), f"rc {r.returncode}")
    # the run heartbeat calls extend(id, 5, who, owner_check=True) in-process: check that path (temp book)
    r = cli("claim", "--who", "runner2", "--cpu", "1", "--minutes", "1", "--wait", "10"); cid3 = r.stdout.strip()
    check("run: heartbeat extend of its own claim works", res.extend(cid3, 5, "runner2", owner_check=True)
          and book()[cid3]["until"] > time.time() + 4 * 60)
    check("run: function-level extend by another name does nothing",
          not res.extend(cid3, 5, "intruder-b", owner_check=True))
    check("run: function-level release by another name does nothing",
          res.release(cid3, "intruder-b", owner_check=True) == 0 and cid3 in book())
    check("run: wrapper-style release of its own claim works",
          res.release(cid3, "runner2", owner_check=True) == 1 and cid3 not in book())
finally:
    shutil.rmtree(TMP, ignore_errors=True)

# Unlimited ram / vram: capacity 0 in settings.json. Runs the CLI against a second temp root.
TMP2 = tempfile.mkdtemp(prefix="res_selftest_unl_")
try:
    with open(os.path.join(TMP2, "settings.json"), "w", encoding="utf-8") as f:
        json.dump({"resources": {"cpu": 4, "gpu": 1, "ram": 0, "vram": 0, "vram_card": 0}}, f)
    env2 = dict(os.environ, AGENTS_ROOT=TMP2)

    def cli2(*args):
        return subprocess.run([sys.executable, "-B", RES, *args], capture_output=True, text=True, env=env2)

    r = cli2("free")
    check("unlimited: free prints unlimited ram and vram",
          r.returncode == 0 and "ram unlimited" in r.stdout and "vram unlimited" in r.stdout, r.stdout.strip())
    env_probe = "import os,sys; print(os.environ['RES_VRAM'], os.environ['RES_RAM'], os.environ['RES_GPU'])"
    r = cli2("run", "--who", "big", "--cpu", "1", "--vram", "500", "--ram", "100000", "--wait", "10", "--",
             sys.executable, "-c", env_probe)
    check("unlimited: --vram 500 --ram 100000 granted, RES_VRAM=500 RES_RAM=100000 RES_GPU=1",
          r.returncode == 0 and r.stdout.split() == ["500", "100000", "1"], (r.stdout + r.stderr).strip()[:120])
    r = cli2("run", "--who", "whole", "--cpu", "1", "--gpu", "--wait", "10", "--", sys.executable, "-c", env_probe)
    check("unlimited: --gpu alone gives RES_GPU=1 and RES_VRAM=0",
          r.returncode == 0 and r.stdout.split() == ["0", "0", "1"], (r.stdout + r.stderr).strip()[:120])
    r = cli2("claim", "--who", "a", "--vram", "300", "--ram", "50000", "--minutes", "5", "--wait", "10")
    ca = r.stdout.strip()
    r2 = cli2("claim", "--who", "b", "--vram", "300", "--ram", "50000", "--minutes", "5", "--wait", "10")
    check("unlimited: two large vram/ram claims both fit side by side", r.returncode == 0 and r2.returncode == 0,
          f"rc {r.returncode}/{r2.returncode}")
    r = cli2("free")
    check("unlimited: free shows the booked amounts", "600 GB booked" in r.stdout and "100000 GB booked" in r.stdout,
          r.stdout.strip())
    r = cli2("claim", "--who", "c", "--cpu", "5", "--wait", "0")
    check("unlimited: cpu stays limited (--cpu 5 of 4 refused)", r.returncode != 0 and "more than" in r.stderr,
          f"rc {r.returncode}")
    r = cli2("release", "--who", "a"); r2 = cli2("release", "--who", "b")
    check("unlimited: release by owner works", "released 1" in r.stdout and "released 1" in r2.stdout)
finally:
    shutil.rmtree(TMP2, ignore_errors=True)

if all(results):
    print("all ok")
else:
    sys.exit(1)
