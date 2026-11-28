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
    media, backup, commands = (tmp_path / name for name in ("media", "backup", "commands"))
    for directory in (media, backup, commands):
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
        MEDIA_STORAGE_ROOT=str(media), BACKUP_ROOT=str(backup),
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
            duplicate = subprocess.run(
                ["bash", str(script_path)], env=env, check=True,
                capture_output=True, text=True, timeout=5,
            )
            assert "backup already running" in duplicate.stdout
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


@pytest.mark.skipif(sys.platform != "linux", reason="планировщик бэкапа на linux")
def test_backup_schedule_uses_local_clock_and_live_override(tmp_path: Path) -> None:
    scripts = {
        "date": 'test -z "${TZ+x}" || exit 1\nprintf "%s\\n" "$NOW"',
        "psql": 'test "${FAIL_SQL:-0}" = 0 || exit 2\nprintf "%s\\n" "$OVERRIDE"',
        "systemctl": (
            'test "${FAIL_START:-0}" = 0 || exit 1\n'
            'printf "%s\\n" "$*" >> "$STATE_DIRECTORY/starts"'
        ),
    }
    for name, script in scripts.items():
        path = tmp_path / name
        path.write_text(f"#!/bin/bash\n{script}\n", encoding="utf-8")
        path.chmod(0o700)

    script_path = Path(__file__).resolve().parents[1] / "deploy/backup-schedule.sh"
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", PGDATABASE="test",
               STATE_DIRECTORY=str(tmp_path), TZ="UTC", OVERRIDE="")
    env.pop("BACKUP_TIME", None)

    def tick(now: str, **changes: str) -> int:
        return subprocess.run(
            ["bash", str(script_path)], env=dict(env, NOW=now, **changes), timeout=5,
        ).returncode

    starts = tmp_path / "starts"
    assert tick("2026-11-28 04:59") == 0
    assert not starts.exists()
    assert tick("2026-11-28 05:00") == 0
    assert tick("2026-11-28 22:00", OVERRIDE="06:00") == 0
    assert tick("2026-11-27 22:00") == 0
    assert len(starts.read_text().splitlines()) == 1

    assert tick("2026-11-29 05:00", BACKUP_TIME="06:30") == 0
    assert len(starts.read_text().splitlines()) == 1
    assert tick("2026-11-29 05:01", BACKUP_TIME="06:30", OVERRIDE="05:00") == 0
    assert len(starts.read_text().splitlines()) == 2

    assert tick("2026-11-30 06:30", FAIL_SQL="1") == 2
    assert tick("2026-11-30 06:30", BACKUP_TIME="24:00") == 1
    assert tick("2026-11-30 06:30", BACKUP_TIME="06:30") == 0
    assert tick("2026-12-01 05:00", FAIL_START="1") == 1
    assert tick("2026-12-01 05:01") == 0
    assert starts.read_text().splitlines() == ["start --no-block imageboard-backup.service"] * 4
