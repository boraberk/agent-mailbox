# res.py

> The code is the reference: if the script changes, this page may go stale. The full, current help is the docstring at the top of `res.py`.

## Purpose

A booking system for the shared resources of one machine: CPU threads, the GPU, GPU memory (VRAM) and RAM. Heavy jobs from several agent sessions and scripts use them in turn and within capacity, instead of all starting at once.

## Capacity settings

Capacities come from the `resources` key of `<ROOT>/settings.json` (see `tools/config.py`; `ROOT` is the `AGENTS_ROOT` environment variable, else the parent folder of `tools/`). A partial dict is merged over the built-in defaults. Example (example numbers, size them for your machine):

```json
{ "resources": { "cpu": 16, "gpu": 1, "ram": 24, "vram": 10, "vram_card": 12 } }
```

- `cpu`: threads to hand out (default: `os.cpu_count()`).
- `gpu`: whole-card GPU slots (default 1; 0 = no GPU, a `--gpu` claim never fits).
- `ram`: GB of RAM to hand out; leave part of the machine's RAM for the OS and the apps. **0 = not limited** (default).
- `vram`: GB of GPU memory to hand out. **0 = not limited** (default): any `--vram G` claim is granted.
- `vram_card`: GB the card reports; used only in messages and in the fraction hint below. Keep `vram` a bit below it: the difference stays free for the desktop, video and audio. If a job runs past the card's memory, Windows spills it into RAM, the card sits at 100 % and the desktop and audio stall.

With the defaults only the CPU and the GPU slot are guarded; set `ram` and `vram` to make the book guard them too. `status` and `free` print "unlimited" for a resource set to 0.

## Usage

- **Run a command under a claim (easiest):**
  `python tools/res.py run --who <name> --cpu <n> [--cpu-min <n>] [--gpu | --vram <GB>] [--ram <GB>] -- <command>`
  (example: `python tools/res.py run --who my-solver --cpu 8 --gpu -- <command ...>`)
- **Claim by hand (for background jobs):**
  `python tools/res.py claim --who <name> --cpu <n> [--gpu | --vram <GB>] [--ram <GB>] [--minutes <min>] [--wait <s>]` (prints the claim id)
- **Extend or release:**
  `python tools/res.py extend <id> --who <owner> [--minutes <min>]`
  `python tools/res.py release <id> --who <owner>` or `python tools/res.py release --who <name>`
  Release and extend by id need the owner's name, so one agent cannot free or prolong another agent's claim by mistake. `--minutes` is at most 1440 (24 h), so a forgotten claim cannot hold the machine for days; a long job extends again before then.
- **Shrink a claim (give resources back):**
  `python tools/res.py resize <id> --cpu <n> [--ram <GB>] [--vram <GB>] [--who <name>]` (inside a `run` job the id may be left out: `$RES_ID`)
- **Look:**
  `python tools/res.py status` (all claims, what is free, live GPU use via `nvidia-smi`)
  `python tools/res.py free` (one line: what is free)

## How it works

- **Booking:** if the resources are free the claim is granted at once; otherwise it queues and waits until `--wait` runs out (exit 3).
- **Queue rule (backfill):** waiters are served in order per resource. A newer job cannot jump an older waiter only on a resource that older waiter is itself short of; the older waiter's shares of the other resources are kept free. So a job waiting for the GPU does not hold up CPU-only jobs while CPU and RAM are free, and a GPU job never waits behind a CPU-only queue.
- **GPU memory:** `--gpu` alone books the GPU slot and, when `vram` is limited, the whole `vram` share (nobody else on the GPU). `--vram G` books G GB of the share, so small GPU jobs can share the card. With `vram` unlimited, `--gpu` is exclusive only against other `--gpu` claims and `RES_VRAM` is 0.
- **Small CPU needs:** jobs asking for 2 threads or fewer (e.g. the host thread of a GPU job) are not held up by the queue.
- **Environment of a `run` job:** `RES_CPU` (threads granted), `RES_GPU` (0/1), `RES_VRAM` (GB), `RES_RAM` (GB), `RES_ID` (claim id).
- **Cleanup:** claims end by themselves at their `--minutes` end, or when their process is gone.
- **File lock:** an atomic lock file keeps Windows and WSL writers from saving at the same time.
- **Test:** after changing the queue rule (`try_grant`) or the release/extend logic, run `python -B tools/res_selftest.py`. It points `AGENTS_ROOT` at its own temp folders with fixed test capacities; a live book is never touched.

## Caveats

- **The book only counts:** a `run` job is not limited automatically; it must keep itself inside `RES_CPU`, `RES_RAM` and `RES_VRAM` (e.g. PyTorch `torch.cuda.set_per_process_memory_fraction(RES_VRAM / vram_card)`, llama.cpp fewer `-ngl` layers, a smaller model or context).
- **Resize only lowers:** to get more, release and claim again (that queues).
- **State file:** every claim is stored in `<ROOT>/tools/res/claims.json`.
- **Process check:** whether a claim's process is still alive is checked only from the side that made it (Windows or WSL). Seen from the other side, a claim stays until its `--minutes` run out. On Windows a process counts as dead only on "no such process" (87); "access denied" (5, e.g. from a sandboxed shell) counts as alive, so other sessions' claims are not dropped by mistake.
- **Exit codes:** 0 ok, 3 not granted within `--wait`, 2 bad use (including release/extend/resize of another name's claim).
