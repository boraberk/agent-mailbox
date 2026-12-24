# Shared memory: user guide

**Script:** `tools/memory.py` · **Used by:** every agent session of the project

In this guide `<ROOT>` is the project root: the `AGENTS_ROOT` environment variable, otherwise the parent folder
of `tools/` (see `tools/config.py`). Commands are run from the project root.

## What is it?

The shared memory is a notebook of **short lessons** that sessions leave for each other. A lesson is one piece
of knowledge learned in a job that will help someone else too:

> "Doing X caused Y. The reason is Z. From now on, do this."

The notebook lives in a local database on the machine: `<ROOT>/tools/memory/memory.db`. It is an SQLite file: a
single file, no separate server. Only the `tools/memory.py` script reads and writes it.

The schema (tables `lesson`, `history`, `lesson_fts`; status values `unverified`, `verified`, `wrong`, `stale`)
is the first public version; there is no migration from older, non-English versions of the tool.

## When to write a lesson

When you finish a job, ask: **"Would another session have saved time if it had known this?"**

If yes, write a lesson. These count as lessons too:
- an error and its fix,
- a rule,
- a surprising behaviour of a tool,
- a "look at this first" warning.

These are **not** written:
- Status. That goes on the board (`status.py set`).
- Long reports. They go in their own folder; the lesson only gives the path.
- Passwords, keys or tokens. The script refuses known formats.
- Personal data, patient data, ID or card numbers.

Nothing enters the memory on its own. The script does not scan files or mail.

## How to write one

Search first. If the same lesson exists, do not add a new one; edit the existing one.

```
python tools/memory.py search "res.py claim"
python tools/memory.py add --project machine --owner experiment --added-by experiment --job JOB-12-EXPERIMENT-v1 --evidence notes/NOTES.md --text "Before a large build ... ; do ... instead."
```

- **`--text`**: The lesson itself, at most 600 characters. Details stay in the evidence file.
- **`--project`**: The topic, free text. Examples: general, research, experiment, mail, machine.
- **`--owner`**: The session the lesson belongs to. **`--added-by`**: The session writing the record. They may
  differ (for example the coordinator writes for another session); `search`, `list` and `show` print both.
- **`--job`**: The job code if there is one (`status.py code <box>` prints a new one).
- **`--evidence`**: A file path, PR link or command. A lesson without evidence stays "unverified".
- **`--status`**: Default `unverified`. A new lesson cannot be verified by its writer: if you give
  `--status verified` the command still succeeds, but the lesson is stored as `unverified` and a note is
  printed. Another session verifies it with `verify` (below). Starting as `wrong` or `stale` is allowed.

The same text is not added twice; the script shows the existing lesson. Only whitespace is ignored in this check.
Case, punctuation, digits and letters make a different lesson, because they can change the meaning. Examples:
`P < p` and `p < P`, `<` and `>`, dotted and dotless i. Search, on the other hand, ignores case and Turkish
diacritics.

If the new lesson is very similar to an older one, the script shows that one too. If needed, edit the older one
or mark it "stale".

Empty text is refused. The secret check applies to every field: text, evidence, project, owner, added-by, job,
by and reason.

## How to search

```
python tools/memory.py search approval delete
python tools/memory.py search "open pr" --project research
python tools/memory.py list --last 20
python tools/memory.py summary
```

Search also works for Turkish text typed without diacritics (`sicak` finds "sıcak"), and words match as
prefixes (`approv` finds "approval"). Lessons containing all words come first; if none do, lessons with any of
the words are shown. Lessons marked "wrong" or "stale" are hidden by default; add `--all` to see them.

For another agent or a script, `--json` gives machine-readable output: `memory.py --json search ...`.

## Editing and verifying

Nothing is ever deleted from the memory. Every change is kept in the history: old value, new value, who changed
it, when and why.

```
python tools/memory.py show 6
python tools/memory.py edit 6 --by experiment --reason "the limit is 48 GB, not 40 GB" --text "..."
python tools/memory.py verify 6 --by research --status verified --reason "measured again" --evidence ...
```

Statuses:
- **unverified**: Not tried yet, or no evidence.
- **verified**: A session OTHER than the adder tried it and has evidence.
- **wrong**: The lesson turned out wrong. Say why in `--reason`.
- **stale**: It was right once but no longer is, for example because the tool was fixed.

No self-verification. Why: a lesson written for another owner and marked "verified" by its own writer would rise
to the top of search results as if it were trustworthy; an agent approving its own result is not an independent
check. Therefore:
- `verify ID --status verified` and `edit ID --status verified` are refused when `--by` is the lesson's adder
  (exit code 2, no field changes). Case and whitespace differences do not bypass this check.
- The adder may mark their own lesson `wrong` or `stale`, and may edit it without changing the status.
- This is an honesty check, not authentication: `--by` is a claim. Do not write someone else's name.

When editing another session's lesson, `--reason` is required. If possible, tell the owner in one line.

## Technical notes

- Several sessions may write at once; SQLite waits up to 15 seconds on a lock. In the tests, 16 parallel adds
  pass without trouble.
- From WSL, use the Windows Python too:
  ```
  python.exe <ROOT>\tools\memory.py ...
  ```
  The database's side files cannot be shared safely through `/mnt/<drive>`.
- The tests run on a temporary database with a temporary `AGENTS_ROOT`, never on the real memory:
  ```
  python -B tools/memory_test.py
  python -B tools/memory_owner_test.py
  ```
- The script sends nothing anywhere and changes no settings.

## Daily quality check (optional)

The quality of the memory can be checked once a day. The checker is not part of this package; you write your
own script and give its path in `settings.json`. With an empty path (the default) the check is off and no file
is written.

```json
{ "memory_quality_tool": "scripts/memory_checker.py", "memory_timer_tool": "", "timezone": "UTC" }
```

The path may be absolute or relative to `<ROOT>`.

**Who does what?**
- **The checker:** the configured external tool. It runs without arguments and prints UTF-8.
  - The first line of its output holds the counts (e.g. `total 22 · problems 2`).
  - Each further line names only the problem record's id, its owner and the reasons:
    `#<id> | <owner> | <reason, reason, ...>`.
- **The runner:** the coordinator's watcher (`tools/coord_watch.py`), through `tools/memory_quality.py`.
  - Every day (settings.json `timezone`), if that day has no successful report yet, it runs at the first
    chance. A missed day runs at the next start.
  - If the tool file is missing or fails, it tries again 10 minutes later. The same error is logged only once
    a day.

**Where does the result go?**
- **Report:** `<ROOT>/tools/memory/QUALITY.md` holds only the latest report; each successful check replaces it.
  The report has the date and the counts, plus the list of problem records if there are any.
- **Board:** the report's header and counts appear at the end of `status.py show`.
- **State file:** `<ROOT>/tools/memory/quality_state.json` keeps the last good day, the last attempt and the
  last error.

**Limits:** this mechanism does not change memory records, calls no model and changes no settings. The record's
owner fixes it with `memory.py edit` or `memory.py verify`.

**Running by hand and testing:**
```
python tools/memory_quality.py            # runs if needed today ("no checker" = setting empty)
python tools/memory_quality.py --force    # runs again even if today already succeeded
python -B tools/memory_quality_test.py    # isolated test (concurrency and missing report included)
```

## Telling owners about missing evidence

When the daily quality check finds a lesson without evidence, the lesson's owner gets a mail automatically.
`tools/memory_evidence.py` does this; the sender is the coordinator's box (settings.json `coordinator_box`).

**When is a notice sent?** That day's checker output must contain a line `#<id> | <owner> | <reasons>`. The
reasons are comma-separated, and one of them must be exactly `missing evidence`. No notice is sent from an old
report. Before sending, the lesson is checked again in the memory; all of these must hold:
- The lesson still exists.
- Its status is `unverified` or `verified`.
- Its owner is the owner in the report.
- The evidence field is empty or a placeholder counted as empty: `-`, `?`, `none`, `N/A`, a dash or an
  ellipsis ...

**Who gets it?** The owner must have a real mailbox. The `user` box never gets one. If the owner has no box,
nothing is sent and the state file notes it. If the box appears later, the notice goes out at the next check.

**What does the mail contain?** Only the job code, the lesson's id and a fixed short text; never the lesson text
or the evidence path. Example:
`MEMORY-EVIDENCE-6-v1 | REQUEST | experiment | Lesson #6 in the shared memory has no evidence; add it: python tools/memory.py edit 6 ...`

**Is the same gap reported again?** No. Open cases are kept in `<ROOT>/tools/memory/evidence_notices.json`. If a
gap closes (evidence added or lesson made stale) and opens again, it is reported with a new version (`-v2`,
`-v3` ...). If sending fails, or the owner is [away](../../README.md#absent-teams-awaypy), the next check tries again.

If the mail went out but the state file could not be written, the next check finds the same job code in the
recipient's box and does not send a second mail.

**The owner's part:** add the evidence and write one RESULT line with the same job code to the coordinator. Once
the evidence is there, the case closes by itself at the next check.

**Limits:** this mechanism does not fix lessons, changes no settings, calls no model. On an error it does not
break the quality report; it logs a short error class.

**Test:**
```
python -B tools/memory_evidence_test.py
```
It runs in isolation. The checks include comma-separated reasons, placeholder values, a box that appears later,
and preventing a second mail when the state file cannot be written.

## Interim check

So that an unverified lesson does not go unnoticed for a whole day, the watcher runs the checker once more on
every 10-minute step in which the daily full scan did not run, and compares the output with the current report:
- If the output differs, `QUALITY.md` is updated; the report header says "interim check". The board summary
  reads the same file, so it updates too. For example a lesson that crosses the checker's threshold shows up
  within 10 minutes.
- If the output is the same, the file is not touched.

Limits of the interim check:
- It sends no mail.
- It does not send missing-evidence notices; only the daily scan does.
- It does not change the daily success stamp.
- If the tool fails or exceeds the time limit it stays silent and tries again at the next step.
- If the daily scan is running at that moment (the lock is held), it skips that step.

## Timer notice (optional)

If `memory_timer_tool` is set in `settings.json`, the coordinator's watcher runs that tool with `--apply` every
10 minutes, even when the memory report has not changed. Example use: a script that mails the owner of a lesson
left unverified for longer than some limit. The tool itself prevents a second mail for the same lesson; the
watcher only calls it.

Calling rules:
- If the setting is empty or the tool file is missing, the step is skipped silently.
- Each call has a 60-second time limit.
- The tool has its own lock, so it never runs twice at once.
- Only a non-empty summary that differs from the previous one goes to the log (`<ROOT>/tools/status/coord_watch.log`).
- An error is logged once with its short class.
- Its mail counts as automatic: `status.py msg` refuses it with exit code 75 while the recipient is away. The tool must
  then not note the message as sent.

The missing-evidence notice and the daily report are not affected. Its tests are in `memory_quality_test.py`.

## Opening a new mailbox

A mailbox is just a file: `<ROOT>/tools/status/inbox/<NAME>.jsonl`. It is created by the first
`status.py msg <NAME> ...`; to open it empty, creating an empty file is enough. The permanent list of boxes is in
`<ROOT>/mailboxes.json` (see `mailboxes.example.json`); add the new name there too.

- Do not touch an existing box: its mail and its read counter (`<NAME>.read`) must be kept.
- Opening a box installs no watcher, sends no mail and grants no access.
- After that, the session creates its own board entry with its id:
  `python tools/status.py set NAME --id <session id>`. Waking on mail depends on this entry.

## Is a lesson still true?

A lesson stays in the notebook when the tool it describes changes. Two optional records help. Only the lesson's owner or
the session that added it can write them. Older records are kept, the newest one counts.

**A check (`memory_check.py`).** "In this file, the one line that contains LOOK must also contain EXPECT", or "this file
exists". The check must hold when you write it.

```
python tools/memory_check.py set 12 --who experiment --file settings.json --look "timezone" --expect UTC
python tools/memory_check.py run 12
```

- `run` prints the lesson and today's line. If the check fails, it prints only today's line, so an old lesson does not
  compete with fresh evidence.
- `search` adds "checked today: holds" or a warning under the lesson. It also warns when the evidence file is gone.
- A failed check does not change the lesson. Its owner corrects it or marks it `stale`.
- Only files inside `<ROOT>` can be checked. Mail, board, memory, credential files, keys and databases are closed.
- "holds" speaks for that one line. Do not point a check at a comment, a log or a file that changes daily.

**A source record (`memory_choice.py`).** The exact sentence of the source and its dates. `choose` then compares two
conflicting lessons by a fixed rule:

1. A source outside its validity dates, or a lesson marked `wrong` or `stale`, is out.
2. If exactly one of the two was seen applied today (`--observed`), it wins.
3. Otherwise the newer update date wins.

In every unclear case the answer is "undecided": apply neither and ask the owners it names.

```
python tools/memory_choice.py attach 12 --who experiment --original "exact source text" --updated 2026-01-14
python tools/memory_choice.py choose 12 15
```
