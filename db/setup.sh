#!/bin/bash
set -e
CONF=/etc/postgresql/14/main/conf.d/neo.conf
sudo tee $CONF >/dev/null <<C
listen_addresses = 'localhost'
max_connections = 20
shared_buffers = 96MB
work_mem = 8MB
maintenance_work_mem = 64MB
effective_cache_size = 400MB
synchronous_commit = off
C
sudo systemctl restart postgresql
sudo -u postgres psql -qtc "select 1 from pg_roles where rolname='ubuntu'" | grep -q 1 || sudo -u postgres createuser ubuntu
sudo -u postgres psql -qtc "select 1 from pg_database where datname='neo'" | grep -q 1 || sudo -u postgres createdb -O ubuntu neo
psql -d neo -q -f ~/neo-automation/db/schema.sql
~/neo-automation/venv/bin/pip -q install psycopg2-binary
psql -d neo -c '\dt'
