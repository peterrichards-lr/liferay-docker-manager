"""Builds the commands that add and remove LDM's hosts-file entries (LDM-#2648).

Pure functions, so the exact text that runs elevated can be executed by the
tests against a temporary file.

Windows. The edit runs in an elevated PowerShell started with
`Start-Process -Verb RunAs`, and it used to be handed over as a plain
`-ArgumentList` string. Two things were wrong with that:

- Nothing waited for it. `Start-Process` returns once the elevated process is
  *launched*, so LDM reported success before the file changed, and could not
  see a failed edit or a declined UAC prompt.
- The removal never worked. Its filter quoted its patterns in double quotes,
  and Windows' command-line parsing strips those on the way into the elevated
  powershell.exe, so what ran was a syntax error. Found by the v2.27.2-pre.4
  and pre.5 Windows verifications, the first runs to exercise it.

So the script now travels as `-EncodedCommand` (base64 UTF-16LE: no quotes,
nothing to strip), the launcher waits for it, and its exit code is LDM's
answer. Literals inside the script are single-quoted; a declined prompt exits
1223 (ERROR_CANCELLED).

POSIX. The per-host `sed` expression looked for the host name *after* the
`# [LDM]` tag, but LDM writes `127.0.0.1 <host> # [LDM]` -- tag last -- so it
never matched an entry LDM had written. It now matches the host as a whole
word followed, somewhere later on the line, by the tag.

Both platforms: a name matches itself AND any subdomain of it. `ldm rm` passed
only the extension subdomains that did not resolve -- but one LDM wrote into
the hosts file does resolve, so it was never removed
(`syntheticsvc.ldmrt8082.test` outlived the v2.27.2-pre.5 Windows run). A
different name that merely ends the same way (`xldmrt8082.test`) never
matches, and nothing without the tag is touched.
"""

from __future__ import annotations

import base64

WINDOWS_HOSTS = r"C:\Windows\System32\drivers\etc\hosts"
ERROR_CANCELLED = 1223


def _ps_literal(value: str) -> str:
    """A PowerShell single-quoted literal: nothing inside is interpreted."""
    return "'" + value.replace("'", "''") + "'"


def windows_append_script(lines: list[str], path: str = WINDOWS_HOSTS) -> str:
    """Append ``lines`` to the hosts file, UTF-8 without a BOM."""
    items = ", ".join(_ps_literal(line) for line in lines)
    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"$path = {_ps_literal(path)}\n"
        f"$lines = @({items})\n"
        # AppendAllText(string, string) writes UTF-8 without a BOM; the
        # leading CRLF keeps the first entry off a last line with no newline.
        '[System.IO.File]::AppendAllText($path, "`r`n" + ($lines -join "`r`n") + "`r`n")\n'
    )


def windows_remove_script(
    hostnames: list[str], tag: str, all_ldm: bool = False, path: str = WINDOWS_HOSTS
) -> str:
    """Drop LDM-tagged lines for ``hostnames`` or their subdomains, or every tagged line."""
    names = ", ".join(_ps_literal(h) for h in hostnames)
    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"$path = {_ps_literal(path)}\n"
        f"$tag = {_ps_literal(tag)}\n"
        f"$names = @({names})\n"
        f"$all = ${'true' if all_ldm else 'false'}\n"
        "$kept = foreach ($line in [System.IO.File]::ReadAllLines($path)) {\n"
        "    $drop = $false\n"
        "    if ($line.Contains($tag)) {\n"
        "        if ($all) { $drop = $true }\n"
        "        foreach ($n in $names) {\n"
        # The name itself, or any subdomain of it: '<anything>.' + name.
        "            if ($line -match ('(^|\\s)([^\\s]+\\.)?' + [regex]::Escape($n) + '(\\s|$)')) { $drop = $true }\n"
        "        }\n"
        "    }\n"
        "    if (-not $drop) { $line }\n"
        "}\n"
        # WriteAllLines(string, string[]) writes UTF-8 without a BOM.
        "[System.IO.File]::WriteAllLines($path, [string[]]@($kept))\n"
    )


def encode_powershell(script: str) -> str:
    """The form `powershell -EncodedCommand` takes: base64 of UTF-16LE."""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def elevated_launcher(script: str) -> str:
    """The `-Command` text that runs ``script`` elevated and waits for it.

    Exits with the elevated script's own exit code, or ERROR_CANCELLED when
    the UAC prompt is declined (Start-Process then throws).
    """
    encoded = encode_powershell(script)
    return (
        "try { "
        "$p = Start-Process powershell -Verb RunAs -Wait -PassThru -WindowStyle Hidden "
        f"-ArgumentList '-NoProfile','-NonInteractive','-EncodedCommand','{encoded}' "
        "-ErrorAction Stop; exit $p.ExitCode "
        f"}} catch {{ Write-Error $_; exit {ERROR_CANCELLED} }}"
    )


def _bre_escape(value: str) -> str:
    """Escape ``value`` for a POSIX basic regular expression in sed."""
    return "".join("\\" + c if c in ".[]*^$\\/" else c for c in value)


def posix_remove_expressions(
    hostnames: list[str], tag: str, all_ldm: bool = False
) -> list[str]:
    """The `sed -e` expressions that drop LDM's entries from /etc/hosts."""
    tag_re = _bre_escape(tag)
    if all_ldm:
        return [f"/{tag_re}/d"]
    # \([^[:space:]]*\.\)\{0,1\}: an optional "<anything>." prefix, so the
    # host's own subdomains match too. BRE, so BSD and GNU sed agree.
    sub = r"\([^[:space:]]*\.\)\{0,1\}"
    return [
        f"/[[:space:]]{sub}{_bre_escape(h)}[[:space:]].*{tag_re}/d" for h in hostnames
    ]
