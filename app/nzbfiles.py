"""What an .nzb will download, read from its file list before anything is fetched.

Fake Usenet posts and malware usually carry programs (.exe, .lnk, .scr ...) instead of, or next to, a video.
An .nzb names its files in each <file subject="...">, so such a release can be refused before it downloads
(Sonarr v5 does the same at grab time for torrents). Files packed inside RARs can't be seen this way;
`programs_in` catches those after the download, at import.
"""
from __future__ import annotations

import html
import os
import re

# Programs and scripts no film or episode release needs. (.com is left out: names like "site.com" in
# unquoted subjects would trip it, and .com programs are long obsolete. .url web shortcuts come with many
# ordinary releases, so they stay allowed.)
DANGEROUS = {".exe", ".scr", ".bat", ".cmd", ".lnk", ".msi", ".msp", ".pif", ".cpl", ".hta", ".vbs", ".vbe",
             ".js", ".jse", ".wsf", ".wsh", ".ps1", ".psm1", ".jar", ".reg", ".dll", ".sys", ".scf", ".apk",
             ".appx", ".msix", ".gadget", ".application"}

_SUBJECT = re.compile(rb"<file\b[^>]*?\bsubject\s*=\s*(\"[^\"]*\"|'[^']*')", re.I)
_QUOTED = re.compile(r'"([^"]+)"')
# Unquoted subjects: "name.ext yEnc (1/50)" or "[3/9] - name.ext (1/50)"
_TAIL = re.compile(r"\s*(?:yenc\b.*|\(\d+/\d+\)\s*)$", re.I)
_NAME = re.compile(r"([^\s\"/\\]+\.[A-Za-z0-9]{2,11})$")


def file_names(nzb: bytes) -> list[str]:
    """The file names an .nzb lists (best effort; obfuscated subjects give whatever they say)."""
    out = []
    for m in _SUBJECT.finditer(nzb or b""):
        subject = html.unescape(m.group(1)[1:-1].decode("utf-8", "replace"))
        q = _QUOTED.search(subject)
        if q:
            out.append(q.group(1).strip())
            continue
        n = _NAME.search(_TAIL.sub("", subject).strip())
        if n:
            out.append(n.group(1))
    return out


def dangerous(names: list[str]) -> list[str]:
    """The program/script files among names, sorted."""
    return sorted({os.path.basename(n) for n in names if os.path.splitext(n)[1].lower() in DANGEROUS})


def programs_in(folder: str, limit: int = 20000) -> list[str]:
    """Program/script files in a downloaded folder (stops after `limit` files)."""
    found, seen = [], 0
    for _dp, _dn, fns in os.walk(folder):
        for f in fns:
            seen += 1
            if os.path.splitext(f)[1].lower() in DANGEROUS:
                found.append(f)
            if seen >= limit:
                return sorted(set(found))
    return sorted(set(found))


def reason(files: list[str]) -> str:
    shown = ", ".join(files[:3]) + (f" and {len(files) - 3} more" if len(files) > 3 else "")
    return f"Contains programs, not just video ({shown})"
