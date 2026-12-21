"""два независимых объекта брендинга без исходников и пользовательских путей"""

import io
import json
import os
import re
import stat
import struct
import subprocess
import sys
import warnings
from pathlib import Path
from uuid import UUID, uuid4

from asyncpg import Pool, Record
from PIL import Image, ImageOps
from starlette.concurrency import run_in_threadpool

from app.core.site_settings_repository import SETTINGS_WRITE_LOCK
from app.repositories.users import UserRecord, UsersRepository
from app.services.media_quota import MediaStorageFull

BRANDING_LOCK = SETTINGS_WRITE_LOCK
KEY = re.compile(r"[a-f0-9]{32}\.png")
BANNER_KEY = re.compile(r"board-[1-9][0-9]*-[a-f0-9]{32}\.jpg")
BANNER_LIMIT = 1024 * 1024
BANNER_TOTAL_LIMIT = 256 * BANNER_LIMIT
BANNER_DECODE_TIMEOUT = 12


def check_ico(data: bytes) -> None:
    # pillow может декодировать вложенный PNG уже при открытии ICO
    if not data.startswith(b"\x00\x00\x01\x00"):
        return
    if len(data) < 6:
        raise ValueError("invalid_branding_image")
    count = int.from_bytes(data[4:6], "little")
    if not 1 <= count <= 256 or len(data) < 6 + 16 * count:
        raise ValueError("invalid_branding_image")
    for index in range(count):
        size, offset = struct.unpack_from("<II", data, 6 + 16 * index + 8)
        if offset < 6 + 16 * count or size < 24 or offset + size > len(data):
            raise ValueError("invalid_branding_image")
        payload = data[offset:offset+size]
        if payload.startswith(b"\x89PNG\r\n\x1a\n"):
            width, height = struct.unpack_from(">II", payload, 16)
        else:
            header, width, height = struct.unpack_from("<Iii", payload)
            if header < 40 or height % 2:
                raise ValueError("invalid_branding_image")
            height //= 2
        if not (0 < width <= 512 and 0 < height <= 512):
            raise ValueError("branding_dimensions_exceeded")
        if payload.startswith(b"\x89PNG\r\n\x1a\n"):
            with Image.open(io.BytesIO(payload)) as frame:
                if getattr(frame, "is_animated", False):
                    raise ValueError("invalid_branding_image")


def normalize_branding(data: bytes, kind: str) -> bytes:
    limit = 2048 if kind == "logo" else 512
    try:
        check_ico(data)
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as source:
                allowed = {"PNG", "JPEG", "WEBP"} if kind == "logo" else {"PNG", "ICO"}
                if source.format not in allowed or getattr(source, "is_animated", False):
                    raise ValueError("invalid_branding_image")
                if source.format == "ICO":
                    sizes = source.ico.sizes()  # type: ignore[attr-defined]
                    if any(w > limit or h > limit for w, h in sizes):
                        raise ValueError("branding_dimensions_exceeded")
                    for size in sizes:
                        source.ico.getimage(size).load()  # type: ignore[attr-defined]
                if not (0 < source.width <= limit and 0 < source.height <= limit):
                    raise ValueError("branding_dimensions_exceeded")
                source.load()
                image = ImageOps.exif_transpose(source).convert("RGBA")
                if kind == "favicon":
                    image.thumbnail((64, 64), Image.Resampling.LANCZOS)
                    canvas = Image.new("RGBA", (64, 64))
                    canvas.paste(image, ((64-image.width)//2, (64-image.height)//2))
                    image = canvas
                # новый объект исключает перенос exif, icc и текстовых метаданных
                clean = Image.new("RGBA", image.size)
                clean.paste(image)
                output = io.BytesIO()
                clean.save(output, format="PNG")
                return output.getvalue()
    except (OSError, SyntaxError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise ValueError("invalid_branding_image") from exc


class BrandingFiles:
    def __init__(self, root: Path) -> None:
        self.root = root

    def directory(self, *, create: bool = True) -> int:
        root = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if create:
                try:
                    os.mkdir("branding", mode=0o700, dir_fd=root)
                except FileExistsError:
                    pass
            return os.open("branding", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        finally:
            os.close(root)

    def write(self, name: str, data: bytes) -> None:
        directory = self.directory()
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
            with os.fdopen(fd, "wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.fsync(directory)
        finally:
            os.close(directory)

    def read(self, name: str) -> bytes:
        if KEY.fullmatch(name) is None and BANNER_KEY.fullmatch(name) is None:
            raise FileNotFoundError
        directory = self.directory(create=False)
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as file:
                info = os.fstat(file.fileno())
                limit = 1024 * 1024 if BANNER_KEY.fullmatch(name) else 20 * 1024 * 1024
                if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                    raise FileNotFoundError
                return file.read()
        finally:
            os.close(directory)

    def cleanup(self, keep: set[str]) -> None:
        self._cleanup(keep, KEY)

    def cleanup_banners(self, keep: set[str]) -> None:
        self._cleanup(keep, BANNER_KEY)

    def banner_bytes(self) -> int:
        directory = self.directory()
        try:
            total = 0
            for name in os.listdir(directory):
                if BANNER_KEY.fullmatch(name):
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if stat.S_ISREG(info.st_mode):
                        total += info.st_size
            return total
        finally:
            os.close(directory)

    def _cleanup(self, keep: set[str], pattern: re.Pattern[str]) -> None:
        directory = self.directory()
        try:
            for name in os.listdir(directory):
                if pattern.fullmatch(name) and name not in keep:
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if stat.S_ISREG(info.st_mode):
                        os.unlink(name, dir_fd=directory)
            os.fsync(directory)
        finally:
            os.close(directory)


async def branding_paths(pool: Pool) -> dict[str, str | None]:
    raw = await pool.fetchval("SELECT value FROM site_settings WHERE key='appearance'")
    appearance = json.loads(raw) if raw else {}
    return {name: appearance.get(name) for name in ("logo_path", "favicon_path")}


def branding_url(path: str | None) -> str | None:
    if path and path.startswith("branding/") and KEY.fullmatch(path[9:]):
        return "/api/v1/site/branding/" + path[9:]
    return None


async def change_branding(pool: Pool, files: BrandingFiles, kind: str,
                          actor_id: int, data: bytes | None) -> None:
    normalized = (
        await run_in_threadpool(normalize_branding, data, kind) if data is not None else None
    )
    async with pool.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock($1)", BRANDING_LOCK)
        try:
            async with conn.transaction():
                raw = await conn.fetchval(
                    "SELECT value FROM site_settings WHERE key='appearance' FOR UPDATE"
                )
                appearance = json.loads(raw) if raw else {}
                name = uuid4().hex + ".png" if normalized is not None else None
                if name is not None:
                    assert normalized is not None
                    await run_in_threadpool(files.write, name, normalized)
                appearance[kind + "_path"] = "branding/" + name if name else None
                await conn.execute(
                    "INSERT INTO site_settings (key,value) VALUES ('appearance',$1::jsonb) "
                    "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()",
                    json.dumps(appearance),
                )
                await UsersRepository(pool).log_moderation_in_transaction(
                    conn, actor_id, "replace_branding" if data is not None else "delete_branding",
                    "site", 0, metadata={"kind": kind},
                )
            # при неопределённом исходе commit файл остаётся для следующей безопасной очистки
            keep = {value[9:] for key in ("logo_path", "favicon_path")
                    if (value := appearance.get(key)) and branding_url(value)}
            try:
                await run_in_threadpool(files.cleanup, keep)
            except OSError:
                pass
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", BRANDING_LOCK)


def normalize_banner(data: bytes) -> bytes:
    """декодировать ограниченное статичное изображение и убрать его метаданные"""

    if len(data) > BANNER_LIMIT:
        raise ValueError("banner_file_too_large")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as source:
                if (source.format not in {"JPEG", "PNG", "WEBP"}
                    or getattr(source, "n_frames", 1) != 1):
                    raise ValueError("invalid_banner_image")
                width, height = source.size
                if not (0 < width <= 4096 and 0 < height <= 4096 and width * height <= 4096 * 1024):
                    raise ValueError("invalid_banner_dimensions")
                source.load()
                image = ImageOps.exif_transpose(source)
                if image.width != 4 * image.height:
                    raise ValueError("invalid_banner_dimensions")
                image = image.convert("RGBA").resize((1600, 400), Image.Resampling.LANCZOS)
                clean = Image.new("RGB", (1600, 400), "white")
                clean.paste(image, mask=image.getchannel("A"))
                for quality in (85, 75, 65, 50, 35):
                    output = io.BytesIO()
                    clean.save(output, format="JPEG", quality=quality, optimize=True)
                    result = output.getvalue()
                    if len(result) <= BANNER_LIMIT:
                        return result
                raise ValueError("banner_output_too_large")
    except (OSError, SyntaxError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise ValueError("invalid_banner_image") from exc


def banner_file(board_id: int, version: UUID) -> str:
    return f"board-{board_id}-{version.hex}.jpg"


def decode_banner(data: bytes) -> bytes:
    """завершить отдельный декодер при превышении времени или ресурсов"""

    try:
        result = subprocess.run(
            [sys.executable, "-m", "app.services.banner_decode"], input=data,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=BANNER_DECODE_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise OSError("banner decoder unavailable") from error
    if result.returncode == 2:
        raise ValueError("invalid_banner_image")
    if result.returncode != 0 or not 0 < len(result.stdout) <= BANNER_LIMIT:
        raise OSError("banner decoder failed")
    return result.stdout


async def cleanup_banner_files(pool: Pool, files: BrandingFiles) -> None:
    """не удалять версии параллельной незавершённой записи"""

    async with pool.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock($1)", BRANDING_LOCK)
        try:
            rows = await conn.fetch(
                "SELECT id, banner_version FROM boards WHERE banner_version IS NOT NULL"
            )
            keep = {banner_file(row["id"], row["banner_version"]) for row in rows}
            await run_in_threadpool(files.cleanup_banners, keep)
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", BRANDING_LOCK)


def banner_url(slug: str, version: UUID | None) -> str | None:
    return f"/api/v1/board-banners/{slug}/{version.hex}.jpg" if version else None


async def banner_board(pool: Pool, slug: str) -> Record | None:
    return await pool.fetchrow(
        "SELECT id, slug, board_type, owner_user_id, banner_version "
        "FROM boards WHERE slug=$1 AND is_active", slug,
    )


def authorize_banner(
    board: Record, actor: UserRecord, *, deleting: bool, reason: str | None,
) -> None:
    if board["board_type"] == "public":
        if actor.role not in {"owner", "admin"}:
            raise PermissionError("banner_forbidden")
    elif board["owner_user_id"] != actor.id:
        if not deleting or actor.role not in {"owner", "admin", "moderator"}:
            raise PermissionError("banner_forbidden")
        if not reason or not reason.strip():
            raise ValueError("banner_removal_reason_required")


async def change_banner(
    pool: Pool, files: BrandingFiles, slug: str, actor: UserRecord,
    data: bytes | None, reason: str | None,
) -> None:
    board = await banner_board(pool, slug)
    if board is None:
        raise LookupError("board_not_found")
    authorize_banner(board, actor, deleting=data is None, reason=reason)
    normalized = await run_in_threadpool(decode_banner, data) if data is not None else None
    async with pool.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock($1)", BRANDING_LOCK)
        try:
            if normalized is not None:
                rows = await conn.fetch(
                    "SELECT id, banner_version FROM boards WHERE banner_version IS NOT NULL"
                )
                keep = {banner_file(row["id"], row["banner_version"]) for row in rows}
                await run_in_threadpool(files.cleanup_banners, keep)
                used = await run_in_threadpool(files.banner_bytes)
                if used + len(normalized) > BANNER_TOTAL_LIMIT:
                    raise MediaStorageFull("board banner storage limit reached")
            async with conn.transaction():
                board = await conn.fetchrow(
                    "SELECT id, board_type, owner_user_id FROM boards "
                    "WHERE slug=$1 AND is_active FOR UPDATE", slug,
                )
                if board is None:
                    raise LookupError("board_not_found")
                authorize_banner(board, actor, deleting=data is None, reason=reason)
                version = uuid4() if normalized is not None else None
                if version is not None:
                    assert normalized is not None
                    await run_in_threadpool(
                        files.write, banner_file(board["id"], version), normalized,
                    )
                await conn.execute(
                    "UPDATE boards SET banner_version=$2 WHERE id=$1", board["id"], version,
                )
                await UsersRepository(pool).log_moderation_in_transaction(
                    conn, actor.id, "replace_board_banner" if version else "delete_board_banner",
                    "board", board["id"], reason=reason.strip() if reason else None,
                )
            rows = await conn.fetch(
                "SELECT id, banner_version FROM boards WHERE banner_version IS NOT NULL"
            )
            keep = {banner_file(row["id"], row["banner_version"]) for row in rows}
            try:
                await run_in_threadpool(files.cleanup_banners, keep)
            except OSError:
                pass
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", BRANDING_LOCK)
