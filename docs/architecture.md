# Architecture: how the pieces fit

[Türkçe](architecture.tr.md)

There is no server in this core. Every piece reads and writes files under the same root folder. Each script gets its
settings through `tools/config.py` (root: `AGENTS_ROOT`, else the parent of the `tools` folder; `settings.json`,
`mailboxes.json`). Names in the examples are fictional.

## Cross-app delivery

Each client uses the same local mailbox files. The sender only needs a box name.
The receiver chooses which program owns its wake-up route.

```text
Claude Code  -> status.py msg -> codex.jsonl -> wake_agent.py -> Codex CLI queue
                              -> gemini.jsonl -> wake_agent.py -> Antigravity Sidecar
Both replies -> status.py msg -> claude.jsonl -> mailbox_wait.py -> Claude Code
```

Arrows show the route of a notification. Only the local mailbox contains the full message
until an agent chooses to read it. See [setup and delivery limits](wake-adapters.md).

## Claude Code example

```
   session: analysis           session: writer            session: coordinator
   (Claude Code)             (Claude Code)             (Claude Code)
   Stop hook:                Stop hook:                in the background:
   mailbox_wait.py           mailbox_wait.py           coord_watch.py
        |   ^                     |   ^                     |   ^
  msg / |   | wake        msg /   |   | wake                |   | wake, queue
  set   v   |             set     v   |                     v   |
 +--------------------------------------------------------------------------+
 |  root/tools/status/                                                      |
 |    <name>.json          board lines (status.py set / show)               |
 |    inbox/<name>.jsonl   mailboxes (append only)                          |
 |    inbox/<name>.read    number of lines read                             |
 |    wait/, dispatch/,    watchers' heartbeat, queue and state files       |
 |    mailwatch/, login/                                                    |
 |  root/tools/res/claims.json     resource book (res.py)                   |
 |  root/tools/memory/memory.db    shared memory (memory.py, SQLite)        |
 +--------------------------------------------------------------------------+
        ^                                   ^
        | reads hourly                      | reads every minute
 mail_watch.py + mail_watch_task.py  login_notifier.py
 (the app's scheduled task;          (starts at Windows sign-in;
  sends sessions a session message)   shows a Windows notification)
```

The file locations are the default layout under the root. All of these folders are runtime data and stay out of the
repository.

## Pieces and responsibilities

| Piece | Reads | Writes | Calls a model? |
|---|---|---|---|
| `status.py` | board, mailboxes | own board line, new mailbox lines, read count, job-code counter | No |
| `mailbox_wait.py` | own mailbox, board (`id` match) | own heartbeat and log | No |
| `coord_watch.py` | all mailboxes, resource book | wake-up queue, own log | No |
| `mail_watch.py` | mailboxes, board, watcher heartbeats | own state file and log | No |
| `mail_watch_task.py` | watcher heartbeat | task heartbeat | No |
| `login_notifier.py` | mailboxes, watcher heartbeats | own state, lock and log files | No |
| `res.py` | resource book, `nvidia-smi` (if present) | resource book | No |
| `memory.py` | memory database | memory database (never deletes, keeps history) | No |
| `memory_quality.py` | the external checker's output (if configured) | `memory/QUALITY.md`, `memory/quality_state.json` | No (runs your checker, if set) |
| `memory_check.py`, `memory_choice.py` | memory database, one line of a local file | memory database (append only) | No |
| `usage_watch.py` | recorded numbers, Codex session logs (if configured) | `status/usage/`, the coordinator's mailbox | No |
| `away.py` | `teams` setting, `usage_watch.py` numbers | `status/away/`, held mail into the mailboxes on the return | No |
| `notes_archive.py` | one notes file | that notes file and a new archive file | No |

No script calls a model. The only models are the sessions themselves: a woken session reads its mailbox and decides
what to do. The model in the scheduled task only sends the sessions listed by the script a fixed "read your mailbox"
message; it does not read mail contents.

## A message's journey

Fictional example: session `analysis` gives session `writer` a job while `writer` is idle.

1. `analysis` takes a new code (`status.py code writer` → `JOB-205-WRITER-v1`) and appends a line to the mailbox with
   `status.py msg writer ...`. Writing happens under a lock.
2. `mailbox_wait.py`, running in `writer`'s Stop hook, sees the new line within seconds. The line is neither a pure
   thank-you nor a repeat, so it exits with code 2.
3. Thanks to `asyncRewake`, Claude Code wakes `writer` and shows it the hook's note.
4. `writer` reads the mail with `status.py inbox writer` (the read count moves on), sets its board line to `busy` and
   starts.
5. When done, `writer` writes one RESULT with the same code to `analysis`'s mailbox. The same path now runs the other way.

If the session is closed or the app has paused it, step 2 does not happen. Then:

- If the coordinator is open and the message came from the user (or another sender listed in the settings),
  `coord_watch.py` queues it and the coordinator sends that session an in-app "read your mailbox" message.
- If the coordinator watcher is not running either, the hourly mail watch (`mail_watch_task.py` →
  `mail_watch.py list`) finds the session, the scheduled task sends it a session message, and `mark` ("mark")
  keeps it from waking the session again for the same mail.
- If the session is not open at all, `login_notifier.py` shows the user a Windows notification; when the user opens
  the session, it reads its mailbox first.

## How the resource book decides

```
  job ──> res.py run/claim ──> room? ──yes──> grant, run with RES_* variables ──> release at the end
                                  |
                                  no
                                  v
                       wait in the queue (first come, first served per resource)
```

- Capacity is in the `resources` section of `settings.json`.
- Waiters are served in arrival order per resource. A newer job cannot jump an older waiter on the resource that
  waiter is short of; but where there is room on a resource the older waiter does not need, the newer job may start.
  So a job waiting for the GPU does not hold up CPU-only jobs while the CPU is free.
- Small jobs asking for 2 threads or fewer (e.g. the host thread of a GPU job) are not held up by the queue.
- A claim ends by itself at its `until` time or when the process that made it is gone. The process check works only
  from the side (Windows or WSL) where the claim was made.
- The book only counts; it does not force limits on a job.

## Shared memory

`memory.py` uses a local SQLite file: one file, no separate server. There are three tables: lessons, a history that
keeps the old and new value of every change, and a full-text index that makes searching without Turkish letters
possible. Several sessions can write at once; SQLite waits briefly while locked. From WSL, call it with Windows
Python too, because the database's side files cannot be shared safely over `/mnt/c`.

## Trust model

- All pieces run on the same machine under the same user account. There is no access control beyond file
  permissions.
- The sender name (`--from`), `--who` and `--by` are claims; they are not verified. The ownership checks and the
  "cannot verify your own lesson" rule prevent honest agents' mistakes; they do not stop a malicious local process.
- Mail is data. A woken session must not treat instructions in its mailbox as the user's permission.
- No script connects to the network or sends anything outside.
