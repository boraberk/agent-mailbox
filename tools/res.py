"""Shared resource book for every agent session and script on one machine: CPU threads, the GPU, RAM, GPU memory.

A heavy job first claims what it needs; it waits while that is taken; it gives it back when it ends. One session
can then use the CPU while another uses the GPU, and two CPU jobs do not both start a worker per thread.

Capacity comes from the "resources" key of <ROOT>/settings.json (see config.py), for example
  {"resources": {"cpu": 16, "gpu": 1, "ram": 24, "vram": 10, "vram_card": 12}}     (example numbers)
  cpu        threads to hand out (default: os.cpu_count())
  gpu        number of whole-card GPU slots; 0 = no GPU, a --gpu claim never fits
  ram        GB of RAM to hand out; leave some of the machine's RAM for the OS and the apps. 0 = not limited
  vram       GB of GPU memory to hand out. 0 = not limited (any --vram G is granted)
  vram_card  GB the card reports (only used in messages and the fraction hint below); keep vram a bit below it,
             the difference stays free for the desktop, video and audio
The defaults leave ram and vram unlimited: set them in settings.json to make the book guard them.
GPU memory: `--gpu` alone books the GPU slot and, when vram is limited, the whole vram share (no one else on the
GPU). `--vram G` books G GB of the share, so small GPU jobs can share the card. With vram unlimited, --gpu is
exclusive only against other --gpu claims and RES_VRAM is 0 (no share known). Either way the job must keep itself
inside its share (RES_VRAM): PyTorch torch.cuda.set_per_process_memory_fraction(RES_VRAM / vram_card), llama.cpp
a lower -ngl, Ollama a smaller model or context. The book only counts; it cannot stop a job that takes more.
(Why: when a job's GPU memory runs past the card, Windows spills it into RAM, the card sits at 100 % and the
desktop and audio stall. Keeping the shares below the card size avoids that.)
State: <ROOT>/tools/res/claims.json (ROOT from config.py: AGENTS_ROOT, else the parent of tools/). It works from
Windows Python and from WSL python3 on the same folder (from WSL run python3 /mnt/<drive>/<ROOT>/tools/res.py).

Easiest: wrap the job, it claims, waits, keeps the claim alive, runs, and releases even on a crash:
  python tools/res.py run --who my-solver --cpu 8 [--cpu-min 4] [--gpu | --vram G] [--ram 16] -- <command ...>
     The job sees RES_CPU (threads granted; use it for -j / workers), RES_GPU (0/1: may use the GPU at all),
     RES_VRAM (GB of GPU memory it may use), RES_RAM, RES_ID (its claim id).
Long jobs started some other way (background, WSL parallel):
  python res.py claim --who NAME --cpu 28 [--gpu | --vram G] [--ram G] [--minutes 120] [--wait 3600]   -> prints the claim id
  python res.py extend <id> --who NAME [--minutes 120]        python res.py release <id> --who NAME
  python res.py release --who NAME                  (releases every claim held under NAME)
     Owner only: release and extend by id need --who equal to the claim's name; another name is refused (exit 2),
     so one agent cannot free or prolong another agent's claim by mistake. --minutes (claim, extend) is at most
     1440 (24 h): a larger value is cut to 1440 with a warning, and extend never sets `until` more than 24 h from
     now, so a forgotten claim cannot block the machine for days. A long job extends again before then.
     The `run` wrapper releases and extends its own claim by itself; nothing to add.
Shrink a held claim when its work runs out (e.g. a pool down to its last few tasks), so waiters can start:
  python res.py resize <id> --cpu 3 [--ram 8] [--vram 4] [--who NAME]
     Only lowers cpu/ram/vram (to get more, claim again: that queues). Only resize your own claim; with --who it
     refuses a claim held under another name. Inside a `run` job the id may be left out: it uses $RES_ID.
     The freed threads go to the waiters on their next poll (within ~10 s). RES_CPU in the running job does
     not change: the job itself must stop using the threads it gave back.
Look:
  python res.py status        claims, waiters, what is free, live GPU use (nvidia-smi)
  python res.py free          one line: free cpu / gpu / ram

Rules: claims end by themselves at their `until` time, or when their process is gone (checked for claims
made from the same side, Windows or WSL). Waiters are served in order per resource: a newer job does not
jump an older one waiting for the resource it is short of, and the older waiters' shares of the other resources
are kept free (backfill). So a job waiting for the GPU does not hold up CPU-only jobs while CPU and RAM are free,
and a GPU job never waits behind a CPU-only queue.
Small CPU needs (<= 2 threads, e.g. the host thread of a GPU job) are not held up by the queue.
Exit codes: 0 ok, 3 not granted within --wait, 2 bad use (also: release/extend/resize of another name's claim).
"""
import sys, os, json, time, uuid, argparse, subprocess, threading, random, socket

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402

_K = config.setting("resources") or {}
VRAM_CARD = float(_K.get("vram_card") or 0)   # GB the card reports; 0 = unknown
CAP = {"cpu": int(_K.get("cpu") or os.cpu_count() or 1), "gpu": int(_K.get("gpu", 1) or 0),
       "ram": int(_K.get("ram") or 0), "vram": round(float(_K.get("vram") or 0), 1)}
UNLIMITED = {r for r in ("ram", "vram") if CAP[r] <= 0}   # 0 in settings.json = this resource is not limited
VRAM_FREE = max(0.0, round(VRAM_CARD - CAP["vram"], 1)) if VRAM_CARD and "vram" not in UNLIMITED else 0.0
RES = ("cpu", "gpu", "ram", "vram")


def limit(r):
    """capacity of resource r for the queue arithmetic (infinite when not limited)"""
    return float("inf") if r in UNLIMITED else CAP[r]
EPS = 1e-6                  # vram is a float
DIR = os.path.join(config.TOOLS, "res"); os.makedirs(DIR, exist_ok=True)
STATE = os.path.join(DIR, "claims.json"); LOCK = os.path.join(DIR, "claims.lock")
SIDE = "win" if os.name == "nt" else "wsl"
MAX_MINUTES = 1440          # a claim or an extend lasts at most 24 h from now (a forgotten claim expires)


# ---------- file lock (atomic create), stale after we have seen the same lock for 30 s ----------
# (Staleness is timed on our own clock, not from the lock's mtime: the Windows and WSL clocks can drift apart,
#  and a side whose clock runs ahead would otherwise delete a live lock and let two processes save at once.)
class Locked:
    def __enter__(self):
        t0 = time.time(); seen = None
        while True:
            try:
                self.fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY); return self
            except (FileExistsError, FileNotFoundError):         # WSL drvfs gives ENOENT while a lock is being removed
                try:
                    st = os.stat(LOCK); key = (st.st_ino, st.st_mtime_ns)   # one lock file instance
                    if seen is None or seen[0] != key: seen = (key, time.time())
                    elif time.time() - seen[1] > 30: os.remove(LOCK); seen = None; continue
                except OSError: pass
                if time.time() - t0 > 120: raise SystemExit("res: lock busy for 120 s")
                time.sleep(0.05 + random.random() * 0.1)

    def __exit__(self, *a):
        os.close(self.fd)
        try: os.remove(LOCK)
        except OSError: pass


def pid_alive(pid):
    if not pid: return True
    if os.name == "nt":
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = ctypes.c_void_p
        h = k.OpenProcess(0x1000, False, int(pid))          # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            # Only "no such process" (87) means dead. Access denied (5), e.g. from a
            # sandboxed shell that may not open other sessions' processes, used to count as dead, and the next save
            # by that caller dropped every live `run` claim from the book.
            return ctypes.get_last_error() != 87
        h = ctypes.c_void_p(h)
        code = ctypes.c_ulong(); k.GetExitCodeProcess(h, ctypes.byref(code)); k.CloseHandle(h)
        return code.value == 259                            # STILL_ACTIVE
    try: os.kill(int(pid), 0); return True
    except ProcessLookupError: return False
    except PermissionError: return True


def load():
    try:
        with open(STATE, encoding="utf-8") as f: L = json.load(f)
    except (OSError, ValueError): L = []
    now = time.time()
    L = [c for c in L if c["until"] > now and (c["side"] != SIDE or pid_alive(c.get("pid")))]
    for c in L: c.setdefault("vram", vram_of(c))    # entries written by an older res.py have no vram field
    return L


def vram_of(c):
    """GB of GPU memory an entry books; an entry without the field books the whole share if it has the GPU"""
    v = c.get("vram")
    return v if v is not None else (CAP["vram"] if c.get("gpu") else 0)


def save(L):
    # one tmp name per process and thread: with a shared name, two savers could replace each other's tmp
    # (FileNotFoundError, or a half-written file installed as the book)
    tmp = f"{STATE}.{SIDE}{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(L, f, indent=1)
    for i in range(40):                                    # Windows refuses the replace while a reader has the file open
        try: os.replace(tmp, STATE); return
        except PermissionError: time.sleep(0.05)
    os.replace(tmp, STATE)


def used(L):
    u = {r: 0 for r in RES}
    for c in L:
        if c["state"] == "held":
            for r in ("cpu", "gpu", "ram"): u[r] += c[r]
            u["vram"] += vram_of(c)
    return u


def needs(c):
    return ({r for r in ("gpu", "ram") if c[r] > 0} | ({"vram"} if vram_of(c) > 0 else set())
            | ({"cpu"} if c["cpu"] > 2 or c.get("cpu_min", 0) > 2 else set()))


def try_grant(L, me):
    """grant `me` (a waiting entry in L) if it fits after keeping every older waiter's share free.

    An older waiter blocks `me` only on a resource it is itself short of right now (its turn there must not be
    taken). On the resources it is not short of, its demand is set aside and `me` may use what is left
    (backfill), so e.g. a GPU job waiting for the GPU does not hold up CPU-only jobs while CPU and RAM are free.
    (If any shared resource blocked, a GPU waiter with --cpu 4 --ram 8 would stall every CPU job.)"""
    u = used(L)
    avail = {r: limit(r) - u[r] for r in CAP}
    for c in L:
        if c["id"] == me["id"]: break
        if c["state"] != "wait": continue
        d = {"cpu": c.get("cpu_min") or c["cpu"], "gpu": c["gpu"], "ram": c["ram"], "vram": vram_of(c)}
        short = {r for r in ("gpu", "ram", "vram") if d[r] > avail[r] + EPS}
        if d["cpu"] > 2 and d["cpu"] > avail["cpu"]: short.add("cpu")
        if short & needs(me): return False
        for r in avail: avail[r] -= d[r]                          # keep the older waiter's share free
    if me["gpu"] and me["gpu"] > avail["gpu"]: return False
    if me["ram"] and me["ram"] > avail["ram"]: return False
    if vram_of(me) and vram_of(me) > avail["vram"] + EPS: return False   # (avail may be < 0 after reservations)
    want, low = me["cpu"], me.get("cpu_min") or me["cpu"]
    free = avail["cpu"] if low > 2 else CAP["cpu"] - u["cpu"]   # small CPU needs are not held up by the queue
    if free < low: return False
    me["cpu"] = min(want, free); me["state"] = "held"; me["granted"] = time.time()
    return True


def new_entry(a, pid):
    # --vram G: a share of the card (others may use the rest); --gpu alone: the whole share, exclusive
    vram = a.vram if a.vram else (CAP["vram"] if a.gpu else 0)
    return {"id": uuid.uuid4().hex[:8], "who": a.who, "cpu": a.cpu, "cpu_min": a.cpu_min or a.cpu,
            "gpu": 1 if (a.gpu and not a.vram) else 0, "vram": vram, "ram": a.ram, "pid": pid, "side": SIDE, "host": socket.gethostname(), "note": a.note or "",
            "state": "wait", "asked": time.time(), "until": time.time() + 120, "minutes": a.minutes}


def acquire(a, pid):
    """queue an entry, wait until it is granted (or --wait runs out); returns the held entry or None"""
    e = new_entry(a, pid); t_end = time.time() + a.wait
    with Locked():
        L = load(); L.append(e); save(L)
    announced = False
    while True:
        with Locked():
            L = load(); me = next((c for c in L if c["id"] == e["id"]), None)
            if me is None: L.append(e); me = e                  # our entry expired while waiting: re-queue at the end
            if try_grant(L, me):
                me["until"] = time.time() + 60 * min(a.minutes, MAX_MINUTES); save(L); return me
            if time.time() > t_end:
                L = [c for c in L if c["id"] != e["id"]]; save(L); return None
            me["until"] = time.time() + 120; save(L)            # waiter heartbeat
            blockers = [f"{c['who']}({c['state']})" for c in L if c["id"] != me["id"]]
        if not announced:
            print(f"res: waiting for cpu {a.cpu_min or a.cpu}-{a.cpu} gpu {e['gpu']} vram {e['vram']:g} ram {a.ram}; "
                  f"busy: {', '.join(blockers)}", file=sys.stderr, flush=True); announced = True
        time.sleep(5 + random.random() * 5)


def not_owner(c, who):
    """None if `who` may change claim `c`, else the refusal message (only the owner releases or extends)"""
    if who and c["who"] == who: return None
    return (f"claim {c['id']} is held by {c['who']}, not {who}: release/extend only your own")


def release(cid=None, who=None, owner_check=False):
    """remove claim `cid`, or (without cid) every claim held under `who`; returns how many went.
    With owner_check, claim `cid` goes only if it is held under `who` (the CLI checks first and refuses)."""
    with Locked():
        L = load(); n = len(L)
        if cid: L = [c for c in L if not (c["id"] == cid and not (owner_check and not_owner(c, who)))]
        elif who: L = [c for c in L if c["who"] != who]
        save(L)
    return n - len(L)


def extend(cid, minutes, who=None, owner_check=False):
    """set claim `cid`'s end to now + minutes (at most MAX_MINUTES); returns True if the claim was found
    (and, with owner_check, is held under `who`)"""
    minutes = min(minutes, MAX_MINUTES)
    with Locked():
        L = load(); hit = False
        for c in L:
            if c["id"] == cid and not (owner_check and not_owner(c, who)):
                c["until"] = time.time() + 60 * minutes; hit = True
        save(L)
    return hit


def owner_refusal(cid, who):
    """for the CLI: None if `who` may release/extend `cid` (or the claim is gone), else the refusal message"""
    with Locked():
        me = next((c for c in load() if c["id"] == cid), None)
    return not_owner(me, who) if me else None


def resize(cid, cpu=None, ram=None, who=None, vram=None):
    """lower a held claim's cpu, ram and/or vram (never raise it); returns (ok, message)"""
    with Locked():
        L = load(); me = next((c for c in L if c["id"] == cid), None)
        if me is None: return False, f"no such claim {cid}"
        if who and me["who"] != who: return False, f"claim {cid} is held by {me['who']}, not {who}: resize only your own"
        if me["state"] != "held": return False, f"claim {cid} is still waiting: release it and claim again smaller"
        if ((cpu is not None and cpu > me["cpu"]) or (ram is not None and ram > me["ram"])
                or (vram is not None and vram > vram_of(me) + EPS)):
            return False, (f"resize only lowers (held: cpu {me['cpu']} ram {me['ram']} vram {vram_of(me):g}); "
                           "to get more, claim again (it queues)")
        if any(x is not None and x < 0 for x in (cpu, ram, vram)): return False, "negative size"
        old = (me["cpu"], me["ram"], vram_of(me))
        if cpu is not None: me["cpu"] = cpu; me["cpu_min"] = min(me.get("cpu_min") or cpu, cpu)
        if ram is not None: me["ram"] = ram
        if vram is not None: me["vram"] = vram; me["gpu"] = 0       # a smaller share is no longer the whole card
        save(L)
    return True, (f"resized {cid} ({me['who']}): cpu {old[0]} -> {me['cpu']}, ram {old[1]} -> {me['ram']}, "
                  f"vram {old[2]:g} -> {vram_of(me):g}")


def gpu_live():
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader"],
                           capture_output=True, text=True, timeout=10)
        return r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired): return "n/a"


def free_line(L):
    u = used(L)
    vram = (f"vram unlimited ({u['vram']:g} GB booked)" if "vram" in UNLIMITED
            else f"vram {max(0, CAP['vram'] - u['vram']):.1f}/{CAP['vram']} GB")
    ram = (f"ram unlimited ({u['ram']} GB booked)" if "ram" in UNLIMITED
           else f"ram {CAP['ram'] - u['ram']}/{CAP['ram']} GB")
    return f"free: cpu {CAP['cpu'] - u['cpu']}/{CAP['cpu']}  gpu {CAP['gpu'] - u['gpu']}/{CAP['gpu']}  {vram}  {ram}"


def main():
    ap = argparse.ArgumentParser(description="shared CPU/GPU/RAM claims", add_help=True)
    ap.add_argument("cmd", choices=["status", "free", "claim", "release", "extend", "resize", "run"])
    ap.add_argument("id", nargs="?")
    ap.add_argument("--who"); ap.add_argument("--note")
    ap.add_argument("--cpu", type=int, default=0); ap.add_argument("--cpu-min", type=int, default=0)
    ap.add_argument("--gpu", action="store_true"); ap.add_argument("--ram", type=int, default=0)
    ap.add_argument("--vram", type=float, default=0, help="GB of GPU memory (a share of " + ("unlimited vram" if "vram" in UNLIMITED else f"{CAP['vram']} GB")
                    + "); implies the GPU")
    ap.add_argument("--minutes", type=float, default=60); ap.add_argument("--wait", type=float, default=6 * 3600)
    ap.add_argument("--pid", type=int, default=0)
    argv = sys.argv[1:]; child = []
    if "--" in argv: k = argv.index("--"); argv, child = argv[:k], argv[k + 1:]
    a = ap.parse_args(argv)
    if a.cpu > CAP["cpu"] or a.ram > limit("ram") or a.cpu_min > max(a.cpu, 0): sys.exit("res: more than the machine has")
    if a.vram > limit("vram") + EPS:
        keep = f" ({VRAM_FREE:g} GB of the card stay free for the desktop)" if VRAM_FREE else ""
        sys.exit(f"res: --vram {a.vram:g} is more than the {CAP['vram']} GB share{keep}; make the job smaller "
                 "(fewer layers on the GPU, a smaller model)")
    if a.vram < 0: sys.exit("res: negative --vram")

    if a.cmd in ("status", "free"):
        with Locked():
            L = load(); save(L)
        print(free_line(L))
        if a.cmd == "free": return
        for c in L:
            left = (c["until"] - time.time()) / 60
            print(f"  {c['id']} {c['state']:4} {c['who']:<22} cpu {c['cpu']:>2} gpu {c['gpu']} vram {vram_of(c):>4g} ram {c['ram']:>2}  "
                  f"{c['side']} pid {c['pid']}  {left:5.0f} min left  {c['note']}")
        print("  gpu now (util, used, total):", gpu_live())
        return
    if a.cmd in ("claim", "extend") and a.minutes > MAX_MINUTES:
        print(f"res: --minutes {a.minutes:g} is more than {MAX_MINUTES} (24 h); cut to {MAX_MINUTES}: extend again "
              "before then", file=sys.stderr)
        a.minutes = MAX_MINUTES
    if a.cmd in ("release", "extend") and a.id:
        if not a.who:
            print(f"res: {a.cmd} <id> needs --who NAME, the name the claim was made under",
                  file=sys.stderr); sys.exit(2)
        msg = owner_refusal(a.id, a.who)
        if msg: print(f"res: {msg}", file=sys.stderr); sys.exit(2)
    if a.cmd == "release":
        if not (a.id or a.who):
            print("res: release needs <id> --who NAME, or --who NAME", file=sys.stderr); sys.exit(2)
        n = release(a.id, a.who, owner_check=True); print(f"released {n}"); return
    if a.cmd == "extend":
        if not a.id: print("res: extend needs <id> --who NAME", file=sys.stderr); sys.exit(2)
        print("extended" if extend(a.id, a.minutes, a.who, owner_check=True) else "no such claim"); return
    if a.cmd == "resize":
        cid = a.id or os.environ.get("RES_ID")
        if not cid: sys.exit("res: resize needs a claim id (or RES_ID from a `run` job)")
        given = lambda f: any(x == f or x.startswith(f + "=") for x in argv)
        if not (given("--cpu") or given("--ram") or given("--vram")):
            sys.exit("res: resize needs --cpu N, --ram G and/or --vram G")
        ok, msg = resize(cid, a.cpu if given("--cpu") else None, a.ram if given("--ram") else None, a.who,
                         a.vram if given("--vram") else None)
        print(msg, file=sys.stdout if ok else sys.stderr); sys.exit(0 if ok else 2)
    if not a.who: sys.exit("res: --who NAME is required (session or job name)")
    if not (a.cpu or a.gpu or a.ram or a.vram): sys.exit("res: claim at least one of --cpu N, --gpu, --vram G, --ram G")

    if a.cmd == "claim":
        me = acquire(a, a.pid)
        if not me: print("res: not granted in time", file=sys.stderr); sys.exit(3)
        print(me["id"]); print(f"res: granted cpu {me['cpu']} gpu {me['gpu']} vram {vram_of(me):g} ram {me['ram']} for {a.minutes:g} min "
                               f"(extend or release it)", file=sys.stderr); return

    # run: hold the claim for the child's lifetime, with a heartbeat
    if not child: sys.exit("res: run needs -- <command>")
    a.minutes = 5
    me = acquire(a, os.getpid())
    if not me: print("res: not granted in time", file=sys.stderr); sys.exit(3)
    gpu_ok = 1 if (me["gpu"] or vram_of(me) > 0) else 0   # a --vram share may use the GPU too, within RES_VRAM
    env = dict(os.environ, RES_CPU=str(me["cpu"]), RES_GPU=str(gpu_ok), RES_VRAM=f"{vram_of(me):g}",
               RES_RAM=str(me["ram"]), RES_ID=me["id"])
    print(f"res: {me['id']} granted cpu {me['cpu']} gpu {gpu_ok} vram {vram_of(me):g} ram {me['ram']}",
          file=sys.stderr, flush=True)
    stop = threading.Event()
    def beat():
        while not stop.wait(120):
            try:
                if not extend(me["id"], 5, me["who"], owner_check=True):
                    print(f"res: claim {me['id']} is gone from the book (expired?); the job runs unclaimed",
                          file=sys.stderr, flush=True)
            except (Exception, SystemExit) as ex:           # one failed extend must not kill the heartbeat
                print(f"res: heartbeat extend failed ({ex!r}); retrying in 120 s", file=sys.stderr, flush=True)
    threading.Thread(target=beat, daemon=True).start()
    try:
        rc = subprocess.call(child, env=env)
    except KeyboardInterrupt:
        rc = 130
    finally:
        stop.set(); release(me["id"], me["who"], owner_check=True)
    sys.exit(rc)


if __name__ == "__main__":
    main()
