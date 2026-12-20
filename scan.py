"""scan.py: scans this folder for secrets, personal data and machine-specific leftovers before it is shared.

Standard library only; it reads files and changes nothing. Run it from anywhere:
  python scan.py            (prints file, line and rule, never the matched text)
  python scan.py --quiet    (only the summary line)
Exit code: 0 when nothing (except the accepted findings listed in ACCEPTED) was found, else 1.

Rules: e-mail addresses, the owner's user name, absolute paths into a private project root or a Windows user
folder, desktop-app session ids (local_...), IPv4 addresses other than 127.0.0.1 / 0.0.0.0, long hex or base64
strings (32 characters or more), API keys starting with sk-, "bearer <token>", password/parola assignments,
private claude.ai links and job codes in the old, non-ASCII format (İŞ-nn / IS-nn; the protocol uses JOB-nn).
Skipped: this file (it contains the patterns), .git/, __pycache__/, binary files.
An accepted finding must be listed in ACCEPTED with a reason.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SELF = os.path.basename(__file__)
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv"}

RULES = [
    ("e-mail", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")),
    ("private root path", re.compile(r"[A-Za-z]:[\\/]+Claude\b|/mnt/[a-z]/Claude\b", re.I)),
    ("user folder path", re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+", re.I)),
    ("session id", re.compile(r"\blocal_[0-9a-f]{6,}", re.I)),
    ("ipv4", re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")),
    ("long hex", re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32,}(?![0-9A-Fa-f])")),
    ("long base64", re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{32,}={0,2}")),
    ("api key sk-", re.compile(r"\bsk-[A-Za-z0-9_-]{8,}")),
    ("bearer token", re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]{8,}", re.I)),
    ("password assignment", re.compile(r"\b(?:password|passwd|pwd|parola|sifre|şifre)\b\s*[:=]\s*\S", re.I)),
    ("claude.ai link", re.compile(r"claude\.ai/(?:artifact|chat|code|project|share)", re.I)),
    ("old job code format", re.compile(r"(?<![A-Za-z])(?:İŞ|IS)-\d{2,}")),   # the protocol uses JOB-<n>
]
OK_IPS = {"127.0.0.1", "0.0.0.0"}

# Private words (your own user name, real name, host names ...) are not written here: list them one per line in
# scan_private.txt next to this file (git-ignored) or in the SCAN_PRIVATE env var, separated by commas.
def _private_words():
    words = [w.strip() for w in os.environ.get("SCAN_PRIVATE", "").split(",")]
    try:
        with open(os.path.join(HERE, "scan_private.txt"), encoding="utf-8") as f:
            words += [w.strip() for w in f if w.strip() and not w.lstrip().startswith("#")]
    except FileNotFoundError:
        pass
    return [w for w in words if w]


for _w in _private_words():
    RULES.append(("owner name", re.compile(re.escape(_w), re.I)))

# (file name relative to this folder, rule, reason). The owner chose their user name as the copyright holder.
ACCEPTED = [
    ("LICENSE", "owner name", "copyright holder chosen by the owner"),
    ("README.md", "owner name", "licence section names the copyright holder"),
    ("README.tr.md", "owner name", "licence section names the copyright holder"),
    ("tools/memory_test.py", "password assignment", "test input proving memory.py rejects secrets"),
    ("tools/wake_agent.py", "ipv4", "X.509 organizationName object identifier in the Windows signer lookup"),
]


def accepted(rel, rule, line, match):
    rel = rel.replace("\\", "/")
    if rule == "owner name" and match.group(0) == "boraberk" and (
            rel in {"CONTRIBUTING.md", "SECURITY.md", ".github/pull_request_template.md"}
            or rel in {".github/ISSUE_TEMPLATE/" + name for name in
                       ("config.yml", "bug_report.md", "feature_request.md")}):
        # Only the account portion of this public repository's canonical URL.
        return (line[:match.start()].endswith("https://github.com/") and
                re.match(r"/agent-mailbox(?:[/#)\s]|$)", line[match.end():]) is not None)
    if not any(rel == f and rule == r for f, r, _ in ACCEPTED):
        return False
    if rule == "owner name":
        return match.group(0) == "boraberk" and (
            line[:match.start()].endswith("Copyright (c) 2026 ") or
            (line.startswith("| boraberk |") and match.start() == 2))
    if rule == "ipv4":
        return line.strip() == 'count = name(info.contents.context, 3, 0, b"2.5.4.10", result, len(result))'
    return (rule == "password assignment" and
            line.strip() == 'rc, r = run("edit", "2", "--by", "test", "--reason", "password: hunter2abc", "--evidence", "x")')


def real_finding(rule, text):
    if rule == "ipv4":
        if text in OK_IPS or any(int(p) > 255 for p in text.split(".")):
            return False
    if rule == "long base64":                     # needs digits and both cases: not a long word or path
        if not (re.search(r"\d", text) and re.search(r"[a-z]", text) and re.search(r"[A-Z]", text)):
            return False
    return True


def files(onerror):
    for dp, dns, fns in os.walk(HERE, onerror=onerror):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for fn in sorted(fns):
            p = os.path.join(dp, fn)
            if os.path.relpath(p, HERE) in (SELF, "scan_private.txt"):   # the pattern files themselves
                continue
            yield p


def main(argv):
    quiet = "--quiet" in argv
    found = acc = scanned = 0
    def unreadable(error):
        nonlocal found
        found += 1
        if not quiet:
            print("%s  unreadable" % os.path.relpath(error.filename or HERE, HERE))
    for p in files(unreadable):
        if os.path.islink(p):
            found += 1
            if not quiet:
                print("%s  symbolic link skipped" % os.path.relpath(p, HERE))
            continue
        try:
            with open(p, "rb") as f:
                raw = f.read()
        except OSError as error:
            unreadable(error)
            continue
        if b"\0" in raw[:4096]:
            continue                               # binary
        scanned += 1
        text = raw.decode("utf-8", errors="replace")
        rel = os.path.relpath(p, HERE)
        for no, line in enumerate(text.splitlines(), 1):
            for rule, rx in RULES:
                for m in rx.finditer(line):
                    if not real_finding(rule, m.group(0)):
                        continue
                    if accepted(rel, rule, line, m):
                        acc += 1
                        continue
                    found += 1
                    if not quiet:
                        print("%s:%d  %s" % (rel, no, rule))
    print("scan: %d files, %d finding(s), %d accepted (see ACCEPTED in scan.py)" % (scanned, found, acc))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
