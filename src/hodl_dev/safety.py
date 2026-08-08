"""Redaction, bounded evidence, and deterministic child environments."""

from __future__ import annotations

import hashlib
import re
import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

_SAFE_PATH: Final = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
_SECRET_ASSIGNMENT: Final = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|authorization|bearer|password|"
    r"passwd|secret|credential|private[_-]?key|token)\b(\s*[:=]\s*)([^\s,;]+)"
)
_BEARER: Final = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_OPENAI_KEY: Final = re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b")
_PEM_BLOCK: Final = re.compile(
    r"-----BEGIN [^-]*(?:PRIVATE KEY|CERTIFICATE)-----.*?-----END [^-]+-----",
    re.DOTALL,
)


def constrained_environment(
    parent: Mapping[str, str],
    *,
    home: Path,
    temp: Path,
    codex_home: Path | None = None,
) -> dict[str, str]:
    """Build a fresh environment; no arbitrary parent variables are inherited."""

    environment = {
        "PATH": _SAFE_PATH,
        "HOME": str(home.resolve()),
        "TMPDIR": str(temp.resolve()),
        "LANG": _safe_locale(parent.get("LANG")),
        "LC_ALL": _safe_locale(parent.get("LC_ALL")),
        "TZ": _safe_timezone(parent.get("TZ")),
        "GIT_TERMINAL_PROMPT": "0",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTEST_ADDOPTS": "-p no:cacheprovider",
    }
    if codex_home is not None:
        environment["CODEX_HOME"] = str(codex_home.resolve())
    return environment


def sanitize_text(
    value: str,
    *,
    limit: int = 4_000,
    redact_paths: Sequence[Path | str] = (),
    keep_tail: bool = False,
) -> str:
    """Redact common credential forms and bound text before durable persistence."""

    text = value.replace("\x00", "�")
    text = _PEM_BLOCK.sub("[REDACTED PEM]", text)
    text = _BEARER.sub("Bearer [REDACTED]", text)
    text = _OPENAI_KEY.sub("[REDACTED API KEY]", text)
    text = _SECRET_ASSIGNMENT.sub(
        lambda match: match.group(1) + match.group(2) + "[REDACTED]", text
    )
    for raw_path in redact_paths:
        path = str(raw_path)
        if path:
            text = text.replace(path, "[REDACTED PATH]")
    if len(text) <= limit:
        return text
    marker = "\n…[bounded output]…\n"
    available = max(0, limit - len(marker))
    if keep_tail:
        return marker + text[-available:]
    return text[:available] + marker


def sanitized_command(argv: Sequence[str]) -> str:
    return sanitize_text(shlex.join(argv), limit=2_000)


def sha256_bytes(*parts: bytes) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part)
        digest.update(b"\x00")
    return digest.hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_locale(value: str | None) -> str:
    if value and re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", value):
        return value
    return "C.UTF-8"


def _safe_timezone(value: str | None) -> str:
    if value and re.fullmatch(r"[A-Za-z0-9_+./-]{1,128}", value) and ".." not in value:
        return value
    return "UTC"
