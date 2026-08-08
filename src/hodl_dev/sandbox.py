"""Small Linux process sandbox primitives used by untrusted development tools."""

from __future__ import annotations

import ctypes
import errno
import os
import platform
import resource
import subprocess
from collections.abc import Callable, Iterable
from functools import lru_cache
from pathlib import Path
from typing import Final

from hodl_dev.errors import ExecutorError

_LANDLOCK_CREATE_RULESET_VERSION: Final = 1
_LANDLOCK_RULE_PATH_BENEATH: Final = 1
_PR_SET_NO_NEW_PRIVS: Final = 38

_FS_WRITE_FILE: Final = 1 << 1
_FS_REMOVE_DIR: Final = 1 << 4
_FS_REMOVE_FILE: Final = 1 << 5
_FS_MAKE_CHAR: Final = 1 << 6
_FS_MAKE_DIR: Final = 1 << 7
_FS_MAKE_REG: Final = 1 << 8
_FS_MAKE_SOCK: Final = 1 << 9
_FS_MAKE_FIFO: Final = 1 << 10
_FS_MAKE_BLOCK: Final = 1 << 11
_FS_MAKE_SYM: Final = 1 << 12
_FS_REFER: Final = 1 << 13
_FS_TRUNCATE: Final = 1 << 14
_NET_BIND_TCP: Final = 1 << 0
_NET_CONNECT_TCP: Final = 1 << 1

_BASE_WRITE_ACCESS: Final = (
    _FS_WRITE_FILE
    | _FS_REMOVE_DIR
    | _FS_REMOVE_FILE
    | _FS_MAKE_CHAR
    | _FS_MAKE_DIR
    | _FS_MAKE_REG
    | _FS_MAKE_SOCK
    | _FS_MAKE_FIFO
    | _FS_MAKE_BLOCK
    | _FS_MAKE_SYM
)

_SYSCALLS: Final = {
    "x86_64": (444, 445, 446),
    "amd64": (444, 445, 446),
    "aarch64": (444, 445, 446),
    "arm64": (444, 445, 446),
    "riscv64": (444, 445, 446),
}


class _RulesetAttrV1(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _RulesetAttrV4(ctypes.Structure):
    _fields_ = [
        ("handled_access_fs", ctypes.c_uint64),
        ("handled_access_net", ctypes.c_uint64),
    ]


class _PathBeneathAttr(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def landlock_abi_version() -> int:
    """Return the supported Landlock ABI version, or zero when unavailable."""

    numbers = _SYSCALLS.get(platform.machine().lower())
    if numbers is None:
        return 0
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.syscall(numbers[0], 0, 0, _LANDLOCK_CREATE_RULESET_VERSION)
    if result < 0:
        return 0
    return int(result)


def require_landlock() -> int:
    version = landlock_abi_version()
    if version < 1:
        raise ExecutorError(
            "Linux Landlock is unavailable; refusing to run an untrusted process without "
            "filesystem write confinement"
        )
    return version


def landlock_preexec(
    writable_roots: Iterable[Path], *, deny_tcp_network: bool
) -> Callable[[], None]:
    """Build a child hook that denies filesystem writes outside explicit roots."""

    version = require_landlock()
    roots = tuple(_existing_resolved_path(path) for path in writable_roots)
    if not roots:
        raise ExecutorError("at least one writable sandbox root is required")

    def apply() -> None:
        _apply_landlock(version, roots, deny_tcp_network=deny_tcp_network)

    return apply


def process_preexec(
    *, file_size_limit: int | None, nested: Callable[[], None] | None
) -> Callable[[], None] | None:
    """Compose explicitly selected child resource and sandbox restrictions."""

    if file_size_limit is not None and file_size_limit < 1:
        raise ExecutorError("child file-size limit must be positive")
    if file_size_limit is None and nested is None:
        return None

    def apply() -> None:
        if file_size_limit is not None:
            resource.setrlimit(resource.RLIMIT_FSIZE, (file_size_limit, file_size_limit))
        if nested is not None:
            nested()

    return apply


def apply_landlock(writable_roots: Iterable[Path], *, deny_tcp_network: bool) -> None:
    """Apply Landlock immediately in a trusted helper before executing repository code."""

    version = require_landlock()
    roots = tuple(_existing_resolved_path(path) for path in writable_roots)
    if not roots:
        raise ExecutorError("at least one writable sandbox root is required")
    _apply_landlock(version, roots, deny_tcp_network=deny_tcp_network)


@lru_cache(maxsize=1)
def _network_namespace_prefix() -> tuple[str, ...]:
    """Return a fail-closed, credential-free network namespace command prefix."""

    executable = "/usr/bin/unshare"
    if not Path(executable).is_file():
        raise ExecutorError("unshare is unavailable; safe verification network isolation failed")
    probe = subprocess.run(
        [executable, "--user", "--map-root-user", "--net", "--fork", "/usr/bin/true"],
        check=False,
        capture_output=True,
        env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"},
        timeout=5,
    )
    if probe.returncode != 0:
        raise ExecutorError(
            "network namespaces are unavailable; refusing to run repository verification code"
        )
    return (
        executable,
        "--user",
        "--map-root-user",
        "--net",
        "--fork",
        "--kill-child",
    )


def network_namespace_prefix() -> list[str]:
    return list(_network_namespace_prefix())


def _apply_landlock(version: int, roots: tuple[Path, ...], *, deny_tcp_network: bool) -> None:
    numbers = _SYSCALLS[platform.machine().lower()]
    libc = ctypes.CDLL(None, use_errno=True)
    handled_fs = _BASE_WRITE_ACCESS
    if version >= 2:
        handled_fs |= _FS_REFER
    if version >= 3:
        handled_fs |= _FS_TRUNCATE
    handled_net = (_NET_BIND_TCP | _NET_CONNECT_TCP) if deny_tcp_network and version >= 4 else 0
    if version >= 4:
        ruleset_attr: ctypes.Structure = _RulesetAttrV4(handled_fs, handled_net)
    else:
        ruleset_attr = _RulesetAttrV1(handled_fs)
    ruleset_fd = libc.syscall(
        numbers[0], ctypes.byref(ruleset_attr), ctypes.sizeof(ruleset_attr), 0
    )
    if ruleset_fd < 0:
        _raise_child_oserror("landlock_create_ruleset")
    try:
        for root in roots:
            _add_path_rule(libc, numbers[1], ruleset_fd, root, handled_fs)
        for device in (Path("/dev/null"), Path("/dev/tty")):
            if device.exists():
                file_access = _FS_WRITE_FILE | (_FS_TRUNCATE if version >= 3 else 0)
                _add_path_rule(libc, numbers[1], ruleset_fd, device, file_access)
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            _raise_child_oserror("prctl(PR_SET_NO_NEW_PRIVS)")
        if libc.syscall(numbers[2], ruleset_fd, 0) != 0:
            _raise_child_oserror("landlock_restrict_self")
    finally:
        os.close(ruleset_fd)


def _add_path_rule(
    libc: ctypes.CDLL,
    add_rule_number: int,
    ruleset_fd: int,
    path: Path,
    allowed_access: int,
) -> None:
    flags = os.O_CLOEXEC | getattr(os, "O_PATH", os.O_RDONLY)
    parent_fd = os.open(path, flags)
    try:
        attr = _PathBeneathAttr(allowed_access, parent_fd)
        if (
            libc.syscall(
                add_rule_number,
                ruleset_fd,
                _LANDLOCK_RULE_PATH_BENEATH,
                ctypes.byref(attr),
                0,
            )
            != 0
        ):
            _raise_child_oserror(f"landlock_add_rule({path})")
    finally:
        os.close(parent_fd)


def _existing_resolved_path(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    if not resolved.exists():
        raise ExecutorError(f"sandbox writable root does not exist: {resolved}")
    return resolved


def _raise_child_oserror(operation: str) -> None:
    error_number = ctypes.get_errno()
    if error_number == 0:
        error_number = errno.EPERM
    raise OSError(error_number, f"{operation}: {os.strerror(error_number)}")
