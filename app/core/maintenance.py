"""согласовать запись и резервное копирование на одном linux-томе"""

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

if sys.platform == "linux":
    import fcntl


@contextmanager
def _open_directory(path: Path) -> Iterator[int]:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


class Maintenance:
    def __init__(self, root: Path, *, require_mount: bool = False) -> None:
        self._locks = root.resolve() / ".locks"
        if sys.platform == "linux":
            if require_mount and not self._locks.parent.is_mount():
                raise RuntimeError("media filesystem is not mounted")
            self._locks.mkdir(mode=0o700, parents=True, exist_ok=True)
            for name in ("backup-admission", "backup-writers"):
                (self._locks / name).mkdir(mode=0o700, exist_ok=True)

    @contextmanager
    def write(self) -> Iterator[bool]:
        """удержать запись до её завершения или отказать без ожидания бэкапа"""

        if sys.platform != "linux":
            yield True
            return
        with _open_directory(self._locks / "backup-writers") as writers:
            try:
                with _open_directory(self._locks / "backup-admission") as admission:
                    fcntl.flock(admission, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    # бэкап закрывает вход и ждёт все ранее допущенные записи
                    fcntl.flock(writers, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True
