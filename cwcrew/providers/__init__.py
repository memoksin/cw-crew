"""What every provider shares: the worker safety tiers (deny / ask / allow) and the default deny and write lists.

Keep these exactly as bin/cw has them: never widen deny.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from pathlib import Path

    from cwcrew.config import Config

# Scouts and reviewers: read-only Bash.
RO_ALLOW: Final = (
    "Bash(rg *)",
    "Bash(grep *)",
    "Bash(fd *)",
    "Bash(eza *)",
    "Bash(ls *)",
    "Bash(wc *)",
    "Bash(head *)",
    "Bash(tail *)",
    "Bash(sed -n *)",
    "Bash(git log*)",
    "Bash(git show*)",
    "Bash(git diff*)",
    "Bash(git status*)",
    "Bash(git blame*)",
)

# Coder rules. Risky but sometimes needed: in -p mode an "ask" rule is a denial, which the worker turns into a
# PERMISSION request for the lead (see SKILL.md). Hard-never actions stay in HARD (--disallowedTools).
CODER_ASK: Final = (
    "Bash(sudo *)",
    "Bash(rm -r *)",
    "Bash(rm -fr *)",
    "Bash(rm -R *)",
    "Bash(chmod *)",
    "Bash(chown *)",
    "Bash(kill *)",
    "Bash(git checkout *)",
    "Bash(git restore *)",
    "Bash(git stash *)",
    "Bash(git rebase *)",
    "Bash(git branch -D *)",
    "Bash(git worktree *)",
    "Bash(brew *)",
    "Bash(npm install -g *)",
    "Bash(pip install *)",
    "Bash(pip3 install *)",
    "Bash(uv tool *)",
    "Bash(sh)",
    "Bash(bash)",
    "Bash(zsh)",
    "Bash(launchctl *)",
    "Bash(osascript *)",
    "Bash(defaults write *)",
    "Bash(open *)",
    "Bash(crontab *)",
    "Bash(taskkill *)",
    "Bash(powershell*)",
    "Bash(pwsh*)",
    "Bash(cmd *)",
    "Bash(cmd.exe*)",
    "Bash(reg add *)",
    "Bash(reg delete *)",
    "Bash(reg import *)",
    "Bash(reg.exe *)",
    "Bash(*Remove-Item*)",
    "Bash(rd *)",
    "Bash(del *)",
    "Bash(rmdir /s*)",
    "Bash(rmdir /S*)",
    "Bash(rmdir //s*)",
    "Bash(rmdir //S*)",
    "Bash(schtasks*)",
    "Bash(sc *)",
    "Bash(sc.exe *)",
    "Bash(setx *)",
    "Bash(wsl*)",
    "Bash(winget *)",
    "Bash(choco *)",
    "Bash(scoop *)",
    "Edit(~/.*)",
    "Write(~/.*)",
    "Edit(~/.claude/**)",
    "Write(~/.claude/**)",
    "Edit(~/Library/**)",
    "Write(~/Library/**)",
    "Edit(~/AppData/**)",
    "Write(~/AppData/**)",
)
HARD: Final = (
    "Bash(git commit*)",
    "Bash(git push*)",
    "Bash(git reset*)",
    "Bash(git clean*)",
    "Bash(git merge*)",
    "Bash(git cherry-pick*)",
    "Bash(git revert*)",
    "Bash(git am*)",
    "Bash(git pull*)",
    "Bash(rm -rf*)",
    "Bash(pkill*)",
    "Bash(killall*)",
    "Bash(kill -1*)",
    "Bash(kill -9 -1*)",
    "Bash(kill -15 -1*)",
    "Bash(kill 0*)",
    "Bash(kill -- -*)",
    "Bash(kill -9 0*)",
    "Bash(kill -15 0*)",
    "Bash(kill -KILL *)",
    "Bash(kill -TERM -*)",
    "Bash(kill -s *)",
    "Bash(shutdown*)",
    "Bash(reboot*)",
    "Bash(halt*)",
    "Bash(diskutil *)",
    "Bash(dd *)",
    "Bash(mkfs*)",
    "Bash(taskkill*/im *)",
    "Bash(taskkill*/IM *)",
    "Bash(taskkill*/fi *)",
    "Bash(taskkill*/FI *)",
    "Bash(diskpart*)",
    "Bash(format *:*)",
    "Bash(format.com *)",
    "Bash(bcdedit*)",
    "Bash(vssadmin *delete*)",
    "Bash(vssadmin *Delete*)",
    "Bash(vssadmin *DELETE*)",
    "Bash(cipher*/w*)",
    "Bash(cipher*/W*)",
)
HOME_DENY: Final = (
    ".ssh",
    ".aws",
    ".azure",
    ".config/gcloud",
    ".gnupg",
    ".netrc",
    ".config/gh",
    ".config/cw-crew/cw.json",
    ".claude/cw.json",
)
GLOB_DENY: Final = (
    "**/cw.json",
    "**/.env",
    "**/.env.*",
    "**/*.pem",
    "**/*.key",
    "**/*.p8",
    "**/*.p12",
    "**/*.pfx",
    "**/*.crt",
    "**/*.cer",
    "**/*.der",
    "**/*.jks",
    "**/*.keystore",
    "**/local.properties",
)
# Writable outside the work dir in every box: temp dirs and build/tool caches (test logs in /tmp, SwiftPM, Godot).
HOME_WRITE: Final = ("Library/Caches", ".cache", "Library/Developer", "Library/Application Support/Godot")
TMP: Final = ("/tmp", "/private/tmp")  # noqa: S108 - sandbox grants, never opened


def is_glob(entry: str) -> bool:
    return any(c in entry for c in "*?[")


def deny_paths(cfg: Config, home: Path, extra: tuple[str, ...] = ()) -> tuple[str, ...]:
    """One deny list for every provider: the defaults + the paths in CW_DENY (+ `extra`, e.g. Codex-only)."""
    return (*(f"{home}/{p}" for p in HOME_DENY), *(e for e in (*cfg.deny, *extra) if not is_glob(e)))


def deny_globs(cfg: Config, extra: tuple[str, ...] = ()) -> tuple[str, ...]:
    """The default secret globs + the entries of CW_DENY (+ `extra`) that contain `*`."""
    return (*GLOB_DENY, *(e for e in (*cfg.deny, *extra) if is_glob(e)))


def sandbox_write(cfg: Config, home: Path, tmpdir: str) -> tuple[str, ...]:
    return (*TMP, tmpdir or "/tmp", *(f"{home}/{p}" for p in HOME_WRITE), *cfg.sandbox_write)  # noqa: S108
