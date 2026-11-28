#!/bin/bash
set -euo pipefail
umask 077
export LC_ALL=C

: "${MEDIA_STORAGE_ROOT:?}" "${BACKUP_ROOT:?}" "${PGDATABASE:?}" "${RUNTIME_DIRECTORY:?}"
media_root=$(realpath -e -- "$MEDIA_STORAGE_ROOT")
backup_root=$(realpath -e -- "$BACKUP_ROOT")
if ! mountpoint -q -- "$media_root" || ! mountpoint -q -- "$backup_root" ||
    [[ "$backup_root/" == "$media_root/"* || "$media_root/" == "$backup_root/"* ]] ||
    [[ $(stat -c %d -- "$media_root") == $(stat -c %d -- "$backup_root") ]]; then
    echo 'media and backup need separate, non-nested mounted filesystems' >&2
    exit 1
fi
if [[ ! -f "$media_root/.volume-id" || -L "$media_root/.volume-id" ]]; then
    echo 'media volume has no inventory marker' >&2
    exit 1
fi

exec 9>"$RUNTIME_DIRECTORY/lock"
flock -n 9
stamp=$(date -u +%Y%m%dT%H%M%SZ)
destination="$backup_root/imageboard-$stamp"
pending=$(mktemp -d -- "$backup_root/.imageboard-$stamp.XXXXXXXX")
resume=()

resume_services() {
    local unit status=0
    for unit in "${resume[@]}"; do
        systemctl start "$unit" || status=1
    done
    return "$status"
}

finish() {
    local status=$?
    trap - EXIT
    resume_services || status=1
    if [[ -n "$pending" ]]; then
        rm -f -- "$pending/database.dump" "$pending/media.tar" "$pending/SHA256SUMS" || status=1
        rmdir -- "$pending" || status=1
    fi
    exit "$status"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# запоминаем только включённые процессы и сначала останавливаем таймер очистки
for unit in imageboard.service imageboard-media-worker.service imageboard-cleanup.timer; do
    state=$(systemctl show --property=ActiveState --value "$unit")
    case "$state" in
        active|activating|reloading) resume+=("$unit") ;;
        inactive|failed) ;;
        *) echo "unexpected state for $unit: $state" >&2; exit 1 ;;
    esac
done
systemctl stop imageboard-cleanup.timer
systemctl stop imageboard.service imageboard-media-worker.service imageboard-cleanup.service

# сохраняем базу и том в одном окне без записи, включая маркер и незавершённые задачи
pg_dump --no-password --format=custom --file="$pending/database.dump"
tar --create --file="$pending/media.tar" --directory="$media_root" \
    --one-file-system --numeric-owner --acls --xattrs \
    --exclude='./.spool' --exclude='./.nginx-body' .
resume_status=0
if resume_services; then
    resume=()
else
    resume_status=1
fi

# публикуем копию атомарно на том же томе и только потом удаляем старые копии
pg_restore --list "$pending/database.dump" >/dev/null
tar --list --file="$pending/media.tar" >/dev/null
(cd "$pending" && sha256sum database.dump media.tar >SHA256SUMS)
sync -f -- "$pending"
mv -T --no-clobber -- "$pending" "$destination"
if [[ -e "$pending" ]]; then
    echo "backup already exists: $destination" >&2
    exit 1
fi
pending=
sync -f -- "$backup_root"

shopt -s nullglob
copies=()
for copy in "$backup_root"/imageboard-*; do
    if [[ -d "$copy" && ! -L "$copy" && ${copy##*/} =~ ^imageboard-[0-9]{8}T[0-9]{6}Z$ &&
        -f "$copy/SHA256SUMS" && ! -L "$copy/SHA256SUMS" ]]; then
        copies+=("$copy")
    fi
done
while ((${#copies[@]} > 7)); do
    copy=${copies[0]}
    retired="$backup_root/.${copy##*/}.pruning-$stamp"
    mv -T --no-clobber -- "$copy" "$retired"
    if [[ -e "$copy" ]]; then
        echo "could not retire backup: $copy" >&2
        exit 1
    fi
    rm -- "$retired/database.dump" "$retired/media.tar" "$retired/SHA256SUMS"
    rmdir -- "$retired"
    copies=("${copies[@]:1}")
done
echo "backup complete: $destination"
exit "$resume_status"
