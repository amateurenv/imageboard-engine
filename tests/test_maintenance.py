"""проверить допуск записи из python и блокировки настоящего скрипта бэкапа"""

import os
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

from app.core.maintenance import Maintenance


@pytest.mark.skipif(sys.platform != "linux", reason="блокировки бэкапа на linux")
@pytest.mark.parametrize("dump_status", [0, 3])
def test_backup_drains_writers_and_releases_maintenance(tmp_path: Path, dump_status: int) -> None:
    media, backup, runtime, commands = (
        tmp_path / name for name in ("media", "backup", "runtime", "commands")
    )
    for directory in (media, backup, runtime, commands):
        directory.mkdir()
    (media / ".volume-id").touch()
    maintenance = Maintenance(media)
    scripts = {
        "mountpoint": "exit 0",
        "stat": 'case "${@: -1}" in */media) echo 1 ;; */backup) echo 2 ;; esac',
        "pg_dump": (
            'touch "$BACKUP_ROOT/dump-started"\n'
            'test -f "$MEDIA_STORAGE_ROOT/writer-completed" || exit 4\n'
            'test "$DUMP_STATUS" = 0 || exit "$DUMP_STATUS"\n'
            'for arg do [[ "$arg" != --file=* ]] || echo dump > "${arg#--file=}"; done'
        ),
        "pg_restore": 'test -s "$2"',
    }
    for name, script in scripts.items():
        path = commands / name
        path.write_text(f"#!/bin/bash\n{script}\n", encoding="utf-8")
        path.chmod(0o700)

    env = dict(
        os.environ, PATH=f"{commands}:{os.environ['PATH']}", PGDATABASE="test",
        MEDIA_STORAGE_ROOT=str(media), BACKUP_ROOT=str(backup), RUNTIME_DIRECTORY=str(runtime),
        DUMP_STATUS=str(dump_status),
    )
    script_path = Path(__file__).resolve().parents[1] / "deploy/backup.sh"
    process = None
    try:
        with maintenance.write() as started:
            assert started
            process = subprocess.Popen(["bash", str(script_path)], env=env)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                with Maintenance(media).write() as allowed:
                    if not allowed:
                        break
                time.sleep(0.01)
            else:
                pytest.fail("бэкап не закрыл допуск новых записей")
            assert not (backup / "dump-started").exists()
            (media / "writer-completed").touch()
        assert process.wait(timeout=5) == dump_status
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=5)
    with maintenance.write() as allowed:
        assert allowed
    assert not list(backup.glob(".imageboard-*"))
    copies = list(backup.glob("imageboard-*"))
    if dump_status == 0:
        (copy,) = copies
        with tarfile.open(copy / "media.tar") as archive:
            assert "./writer-completed" in archive.getnames()
    else:
        assert not copies
