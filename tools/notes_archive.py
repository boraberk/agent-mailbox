r"""notes_archive.py: move the oldest sections of a long, running notes file into an archive file. Nothing is lost.

The notes file is a header (everything before its first "## " heading), then "## " sections, oldest first. Every section
BEFORE the first heading that contains the --keep-from text goes to the archive file. The header and the sections from
that heading on stay, and a short section after the header points to the archive.

  python tools/notes_archive.py notes/NOTES.md notes/archive/NOTES-2025.md --keep-from "January 2026" --dry-run
  python tools/notes_archive.py notes/NOTES.md notes/archive/NOTES-2025.md --keep-from "January 2026"
         [--title "# Notes of 2025"] [--pointer "Older notes"]

Safety: an existing archive file is never touched; archived and kept text together must equal the original; if the notes
file changed while the tool ran (another session writing), nothing is changed; the notes file is replaced in one step.
"## " lines inside a fenced code block are not headings. Exit 0 done, 1 refused (nothing changed), 2 bad arguments.
"""
import argparse
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import status  # noqa: E402  (replace_file)


def headings(lines):
    """indexes of the "## " headings outside fenced code blocks"""
    found, fence = [], None
    for i, line in enumerate(lines):
        m = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if m and fence is None:
            fence = m[1]
        elif m and m[1][0] == fence[0] and len(m[1]) >= len(fence) and not m[2].strip():
            fence = None
        elif fence is None and line.startswith("## "):
            found.append(i)
    return found


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("notes")
    ap.add_argument("archive")
    ap.add_argument("--keep-from", required=True, help="text in the first '## ' heading that stays")
    ap.add_argument("--title", help="first line of the archive file")
    ap.add_argument("--pointer", default="Older sections archived", help="heading of the section that points to the archive")
    ap.add_argument("--dry-run", action="store_true", help="only show what would move")
    a = ap.parse_args(argv)

    if os.path.lexists(a.archive):
        sys.exit("refused: the archive file exists: %s" % a.archive)
    try:
        before = os.stat(a.notes)
        with open(a.notes, encoding="utf-8", newline="") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        sys.exit("refused: the notes file cannot be read (%s)" % type(e).__name__)
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = re.findall(r"[^\n]*\n|[^\n]+$", text)
    heads = headings(lines)
    if not heads:
        sys.exit("refused: no '## ' sections")
    keep = [i for i in heads if a.keep_from in lines[i]]
    if not keep:
        sys.exit("refused: no '## ' heading contains %r" % a.keep_from)
    start, stop = heads[0], keep[0]
    if stop == start:
        sys.exit("refused: nothing to archive, the first section already matches")
    count = heads.index(stop)
    first, last = lines[start][3:].strip(), lines[heads[count - 1]][3:].strip()
    print("header lines that stay: %d" % start)
    print("sections that move: %d (%d lines), from %r to %r" % (count, stop - start, first, last))
    print("lines that stay after them: %d, from %r" % (len(lines) - stop, lines[stop].strip()))
    if a.dry_run:
        return 0

    folder, target = os.path.dirname(os.path.abspath(a.notes)), os.path.abspath(a.archive)
    try:
        where = os.path.relpath(target, folder).replace("\\", "/")
    except ValueError:                             # another Windows drive
        where = target
    name = os.path.basename(a.notes)
    head = "%s%s%sMoved here from `%s` by notes_archive.py. The header and the newer sections stay there.%s%s" % (
        a.title or "# %s archive: sections before \"%s\"" % (name, a.keep_from), nl, nl, name, nl, nl)
    pointer = "## %s%s- %d older section(s) (%s ... %s) are in `%s`.%s%s" % (a.pointer, nl, count, first, last, where, nl, nl)
    header, body, rest = "".join(lines[:start]), "".join(lines[start:stop]), "".join(lines[stop:])
    if header + body + rest != text:
        sys.exit("refused: the parts do not add up to the original, nothing written")

    os.makedirs(os.path.dirname(target), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    written = False
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(header + pointer + rest)
        with open(target, "x", encoding="utf-8", newline="") as f:
            written = True
            f.write(head + body)
            f.flush()
            os.fsync(f.fileno())
        now = os.stat(a.notes)
        if (now.st_mtime_ns, now.st_size, now.st_ino) != (before.st_mtime_ns, before.st_size, before.st_ino):
            raise RuntimeError("the notes file changed while the tool ran (another writer?)")
        status.replace_file(tmp, a.notes)
    except (OSError, RuntimeError) as e:
        os.remove(tmp)
        if written:
            os.remove(target)                      # made by this run a moment ago; the notes file still has everything
        sys.exit("refused: %s; nothing changed, try again" % (e if isinstance(e, RuntimeError) else type(e).__name__))
    print("done: %s, %s" % (a.notes, a.archive))
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    sys.exit(main())
