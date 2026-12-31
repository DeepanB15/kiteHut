"""
Sandbox and Security Validators for Tool Execution.

Enforces:
1. Path confinement (no directory traversal outside repository workspace,
   including through symlinks).
2. Sensitive-path protection (.env, credentials, private keys, internal
   metadata such as .git and .kitehut).
3. Command safety (best-effort rejection of destructive commands and
   sanitized environment inheritance).

This is **not** an OS sandbox.  Shell commands are still executed by the host
operating system with the operating system user's privileges; the checks here
reduce accidental damage, they do not contain a determined attacker.
"""

from pathlib import Path
import os
import re
import shlex
from typing import Dict, Optional

from app.core.path_guard import PathContainmentError, resolve_repository_path


class SecurityViolationError(Exception):
    """Raised when an operation violates sandbox security policies."""


#: Directory names whose contents are never exposed to generic file tools.
SENSITIVE_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".kitehut",
        ".ssh",
        ".aws",
        ".gnupg",
    }
)

#: Exact file names that commonly contain credentials or private material.
SENSITIVE_NAMES = frozenset(
    {
        ".env",
        ".npmrc",
        ".pypirc",
        ".netrc",
        ".dockercfg",
        "credentials",
        "credentials.json",
        "secrets",
        "secrets.json",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        ".htpasswd",
    }
)

SENSITIVE_SUFFIXES = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".kdbx",
)

#: Examples and templates are safe to read and document.
_ENV_TEMPLATE_NAMES = frozenset(
    {".env.example", ".env.sample", ".env.template", ".env.dist"}
)


def is_sensitive_path(path: Path, repository_root: Path) -> bool:
    """True when ``path`` must not be exposed by generic file/search tools."""
    try:
        rel = path.resolve().relative_to(repository_root.resolve())
    except (ValueError, OSError, RuntimeError):
        # If containment cannot be established, treat it as sensitive.
        return True
    parts = [part.lower() for part in rel.parts]
    if any(part in SENSITIVE_DIRS for part in parts):
        return True
    if not parts:
        return False
    name = parts[-1]
    if name in SENSITIVE_NAMES:
        return True
    if name.startswith(".env.") and name not in _ENV_TEMPLATE_NAMES:
        return True
    if name.startswith(("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")):
        return True
    if name.endswith(SENSITIVE_SUFFIXES):
        return True
    if name.endswith(".json") and any(
        token in name for token in ("credential", "secret", "service-account")
    ):
        return True
    return False


class PathValidator:
    """Validates and confines file system operations within repository boundaries."""

    @staticmethod
    def resolve_safe_path(
        target_path: str,
        repository_path: str,
        *,
        allow_sensitive: bool = False,
    ) -> Path:
        """
        Resolves a target path against the repository workspace root.
        Ensures the path does not escape the repository boundary, including
        through symbolic links, and refuses sensitive files.
        """
        repo_root = Path(repository_path).resolve()
        if not isinstance(target_path, str) or not target_path.strip():
            raise SecurityViolationError("Path must be a non-empty string.")
        candidate = Path(target_path)

        if not candidate.is_absolute():
            if target_path.strip() in (".", "./", ".\\"):
                resolved = repo_root
            else:
                # Reuse the containment guard: rejects '..', absolute forms and
                # symlink escapes after resolution.
                try:
                    resolved = resolve_repository_path(repo_root, target_path)
                except PathContainmentError as exc:
                    raise SecurityViolationError(
                        f"Path traversal detected: '{target_path}' is outside repository '{repo_root}'"
                    ) from exc
        else:
            try:
                resolved = candidate.resolve()
            except (OSError, RuntimeError) as exc:
                raise SecurityViolationError(f"Path cannot be resolved: '{target_path}'") from exc
            try:
                resolved.relative_to(repo_root)
            except ValueError:
                raise SecurityViolationError(
                    f"Path traversal detected: '{target_path}' is outside repository '{repo_root}'"
                )
            if resolved == repo_root:
                # Directory root itself is allowed for search/list tools.
                pass

        if not allow_sensitive and resolved != repo_root and is_sensitive_path(resolved, repo_root):
            rel = resolved.relative_to(repo_root).as_posix()
            raise SecurityViolationError(
                f"Access to sensitive file or directory is not allowed: '{rel}'"
            )

        return resolved

    @staticmethod
    def is_contained(path: Path, repository_path: str) -> bool:
        """Return True when ``path`` resolves inside ``repository_path``."""
        try:
            root = Path(repository_path).resolve()
            Path(path).resolve().relative_to(root)
            return True
        except (ValueError, OSError, RuntimeError):
            return False

    @staticmethod
    def assert_safe_existing_file(path: Path, repository_path: str) -> Path:
        """Validate an existing file discovered by a directory walk."""
        root = Path(repository_path).resolve()
        try:
            resolved = Path(path).resolve()
            resolved.relative_to(root)
        except (ValueError, OSError, RuntimeError):
            raise SecurityViolationError(
                f"Path escapes repository '{root}': '{path}'"
            )
        if is_sensitive_path(resolved, root):
            rel = resolved.relative_to(root).as_posix()
            raise SecurityViolationError(
                f"Access to sensitive file or directory is not allowed: '{rel}'"
            )
        return resolved


class CommandValidator:
    """Inspects shell commands to prevent catastrophic operations."""

    MAX_COMMAND_LENGTH = 4000

    # Blacklist of catastrophic commands and host-level destructive actions.
    DANGEROUS_PATTERNS = [
        r"\brm\s+(-[rfRF]+[a-zA-Z]*\s+)?(/|/root|/bin|/usr|/etc|/var|/home|C:\\\\Windows|C:\\\\)",
        r"\brm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+(\$HOME|~)(/|\s|$)",
        r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",  # Fork bomb
        r"\bmkfs\b",
        r"\bdd\s+if=.*\sof=/dev/[a-z]+",
        r"\b(curl|wget)\s+.*\|\s*(sh|bash|zsh|powershell|pwsh)\b",
        r"\bshutdown\b",
        r"\breboot\b",
        r"\bformat\s+[c-zC-Z]:",
        r"\bsudo\b",
        r"\b(chmod|chown)\s+(-[a-zA-Z]+\s+)*(777|000)\b",
        r"\bgit\s+push\s+.*(--force|-f)\b",
        r"\bgit\s+reset\s+--hard\b",
        r"\breg\s+delete\b",
        r"\bRemove-Item\b.*-(Recurse|Force)\b",
        r"\b(del|erase)\s+/[sqf]\b",
        r"\brd\s+/s\b",
    ]

    @classmethod
    def validate_command(cls, command: str) -> None:
        """
        Validate shell command against dangerous patterns.
        Raises SecurityViolationError if a dangerous pattern is detected.
        """
        if not isinstance(command, str) or not command or not command.strip():
            raise SecurityViolationError("Empty command is not allowed.")
        if "\x00" in command:
            raise SecurityViolationError("Command contains a NUL byte.")
        if "\n" in command or "\r" in command:
            raise SecurityViolationError("Multi-line commands are not allowed.")

        cmd_clean = command.strip()
        if len(cmd_clean) > cls.MAX_COMMAND_LENGTH:
            raise SecurityViolationError(
                f"Command is longer than {cls.MAX_COMMAND_LENGTH} characters."
            )
        for pattern in cls.DANGEROUS_PATTERNS:
            if re.search(pattern, cmd_clean, re.IGNORECASE):
                raise SecurityViolationError(
                    f"Command blocked by safety policy: matched dangerous pattern '{pattern}'"
                )


def quote_shell_argument(value: str) -> str:
    """Quote a single argument for the host shell used by ``shell=True``.

    These quotes prevent argument injection; they do not sandbox a command.
    Explicit command strings remain intentionally executable after opt-in.
    """
    value = str(value)
    if os.name == "nt":
        import subprocess

        return subprocess.list2cmdline([value])
    return shlex.quote(value)


#: Environment variables passed to agent shell commands (allowlist).
_SAFE_ENV_KEYS = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "LANG",
    "LC_ALL",
    "TERM",
    "PYTHONIOENCODING",
    "VIRTUAL_ENV",
)

_SECRET_ENV_RE = re.compile(
    r"(TOKEN|SECRET|PASSWORD|PASSWD|API[_-]?KEY|PRIVATE[_-]?KEY|CREDENTIAL|AUTH|AWS_|GITHUB_|OPENAI_|ANTHROPIC_|SSH_)",
    re.IGNORECASE,
)


def safe_subprocess_env() -> Dict[str, str]:
    """Return a minimal, secret-free environment for child processes."""
    env: Dict[str, str] = {}
    for key in _SAFE_ENV_KEYS:
        if key in os.environ:
            env[key] = os.environ[key]
    # Defensive: never pass anything that looks like a credential even if a
    # caller adds it to the allowlist later.
    return {k: v for k, v in env.items() if not _SECRET_ENV_RE.search(k)}


def clamp_timeout(timeout: Optional[int], *, default: int, maximum: int = 300) -> int:
    """Bound subprocess timeouts to a positive, finite range."""
    try:
        value = int(timeout if timeout is not None else default)
    except (TypeError, ValueError):
        value = default
    return max(1, min(maximum, value))
