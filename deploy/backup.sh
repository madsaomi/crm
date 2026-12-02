#!/bin/sh
# Daily backups of the database and the contract scans into /backups
# (./backups on the server — copy that folder to another disk regularly).
#
#   backup.sh                      — run forever: a backup every day at BACKUP_AT
#   backup.sh once                 — one backup now and exit
#   backup.sh restore DB [MEDIA]   — restore from files in /backups (stop `web` first!)
set -eu

export PGPASSWORD="$POSTGRES_PASSWORD"
DB_ARGS="-h db -U $POSTGRES_USER -d $POSTGRES_DB"

backup_once() {
    stamp=$(date +%Y-%m-%d_%H%M)
    pg_dump $DB_ARGS -Fc -f "/backups/db_$stamp.dump.part"
    mv "/backups/db_$stamp.dump.part" "/backups/db_$stamp.dump"
    tar -czf "/backups/media_$stamp.tar.gz.part" -C /media .
    mv "/backups/media_$stamp.tar.gz.part" "/backups/media_$stamp.tar.gz"
    find /backups -name 'db_*.dump' -mtime "+${BACKUP_KEEP_DAYS:-30}" -delete
    find /backups -name 'media_*.tar.gz' -mtime "+${BACKUP_KEEP_DAYS:-30}" -delete
    echo "$(date '+%Y-%m-%d %H:%M') backup done: db_$stamp.dump, media_$stamp.tar.gz"
}

restore() {
    db_file="/backups/$1"
    [ -f "$db_file" ] || { echo "No such file: $db_file" >&2; exit 1; }
    pg_restore $DB_ARGS --clean --if-exists --no-owner "$db_file"
    echo "database restored from $1"
    if [ $# -ge 2 ]; then
        media_file="/backups/$2"
        [ -f "$media_file" ] || { echo "No such file: $media_file" >&2; exit 1; }
        find /media -mindepth 1 -delete
        tar -xzf "$media_file" -C /media
        echo "scans restored from $2"
    fi
}

case "${1:-}" in
    once) backup_once ;;
    restore) shift; restore "$@" ;;
    *)
        # No backup at start: the CRM may still be creating its tables.
        while true; do
            now=$(date +%s)
            next=$(date -d "today ${BACKUP_AT:-02:00}" +%s)
            [ "$next" -gt "$now" ] || next=$(date -d "tomorrow ${BACKUP_AT:-02:00}" +%s)
            sleep $((next - now))
            backup_once
        done
        ;;
esac
