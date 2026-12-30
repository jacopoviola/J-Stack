"""One trusted POSIX control directory, one cooperative writer at a time."""

import fcntl
import json
import math
import os
import secrets
from contextlib import contextmanager


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _finite(token):
    number = float(token)
    if not math.isfinite(number):
        raise ValueError("nonfinite JSON number")
    return number


def _decode(data):
    return json.loads(data, object_pairs_hook=_unique, parse_float=_finite,
                      parse_constant=_finite)


def _version(sequence, epoch):
    if any(type(n) is not int or n < 0 for n in (sequence, epoch)):
        raise ValueError("invalid sequence or epoch")
    return sequence, epoch


class Store:
    """Only valid in the owning process during a locked() block."""

    def __init__(self, fd):
        self._fd = fd
        self._pid = os.getpid()

    def _directory(self, name):
        if self._fd is None or os.getpid() != self._pid:
            raise ValueError("inactive store")
        if not isinstance(name, str) or name in ("", ".", "..") or "/" in name:
            raise ValueError("expected a single filename")
        return self._fd

    def read(self, name):
        directory = self._directory(name)
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
        with os.fdopen(fd, encoding="utf-8") as source:
            return _decode(source.read())

    def write(self, name, obj):
        directory = self._directory(name)
        data = json.dumps(obj, allow_nan=False, sort_keys=True) + "\n"
        _decode(data)  # Reject e.g. numeric and string keys that serialize alike.
        temporary = ".pending-" + secrets.token_hex(16)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                     0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
            raise
        # A failure here means uncertain durability. Re-read before any retry.
        os.fsync(directory)

    def cas(self, name, expected_sequence, expected_epoch, obj):
        current = self.read(name)
        if not isinstance(current, dict) or not isinstance(obj, dict):
            raise ValueError("record must be a JSON object")
        expected = _version(expected_sequence, expected_epoch)
        if _version(current.get("sequence"), current.get("epoch")) != expected:
            raise ValueError("stale sequence or epoch")
        sequence, epoch = _version(obj.get("sequence"), obj.get("epoch"))
        if sequence != expected_sequence + 1 or epoch not in (expected_epoch, expected_epoch + 1):
            raise ValueError("invalid sequence or epoch transition")
        self.write(name, obj)


@contextmanager
def locked(directory):
    """Lock the stable directory inode, never a record replaced by rename."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        store = Store(fd)
        try:
            yield store
        finally:
            store._fd = None
    finally:
        os.close(fd)
