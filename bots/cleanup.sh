#!/usr/bin/env bash
# Weekly: delete logs older than 30 days, back up the Oracle database, keep the last 4 backups.
D=/home/ubuntu/neo-automation
find $D/logs -name '*.log' -mtime +30 -delete
mkdir -p $D/backups
pg_dump -Fc neo > $D/backups/neo-$(date +%Y%m%d-%H%M).dump
ls -1t $D/backups/neo-*.dump | tail -n +5 | xargs -r rm -f
