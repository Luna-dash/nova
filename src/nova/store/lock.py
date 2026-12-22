"""Advisory OS lock: must be held around Store and all execution."""
import os
from pathlib import Path


class HomeLockedError(RuntimeError):
    """The data directory could not be locked for exclusive use."""


class HomeLock:
    def __init__(self, home):
        self.home = Path(home)
        self.file = None

    def __enter__(self):
        self.home.mkdir(parents=True, exist_ok=True)
        handle = (self.home / 'owner.lock').open('a+b')
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b'0')
                handle.flush()
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise HomeLockedError('NOVA home already locked') from exc
        self.file = handle
        return self

    def __exit__(self, *args):
        if self.file:
            self.file.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_UN)
            self.file.close()
            self.file = None
