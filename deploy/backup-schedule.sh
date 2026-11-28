#!/bin/bash
set -euo pipefail
umask 077
export LC_ALL=C
unset TZ

: "${STATE_DIRECTORY:?}" "${PGDATABASE:?}"
exec 9<"$STATE_DIRECTORY"
flock -nx 9 || exit 0

read -r today now <<< "$(date '+%F %H:%M')"
last_attempt="$STATE_DIRECTORY/last-attempt"
if [[ -f "$last_attempt" && ! $(< "$last_attempt") < "$today" ]]; then
    exit 0
fi

override=$(psql -w -X -tA -v ON_ERROR_STOP=1 -c \
    "SELECT COALESCE((SELECT value->>'time' FROM site_settings WHERE key = 'backup'), '')")
scheduled=${override:-${BACKUP_TIME-05:00}}
if [[ ! $scheduled =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]]; then
    echo 'backup time must use HH:MM in server time' >&2
    exit 1
fi
[[ $now < "$scheduled" ]] && exit 0

# отмечаем попытку до запуска, чтобы сбой не блокировал запись каждую минуту
printf '%s\n' "$today" > "$last_attempt.tmp"
mv -T -- "$last_attempt.tmp" "$last_attempt"
if ! systemctl start --no-block imageboard-backup.service; then
    # повторяем проверку, если systemd не принял запуск
    rm -- "$last_attempt"
    exit 1
fi
