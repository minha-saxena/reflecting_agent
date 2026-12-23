#!/bin/bash
# Creates the least-privilege role the agent connects as. The agent also runs
# every query in a READ ONLY transaction, but a SELECT-only role means a bug
# there still can't write anything.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v ro_password="$SQL_AGENT_RO_PASSWORD" <<-'EOSQL'
	CREATE ROLE sql_agent_ro LOGIN PASSWORD :'ro_password';
	ALTER ROLE sql_agent_ro SET default_transaction_read_only = on;
	ALTER ROLE sql_agent_ro SET statement_timeout = '30s';
	GRANT CONNECT ON DATABASE :"DBNAME" TO sql_agent_ro;
	GRANT USAGE ON SCHEMA public TO sql_agent_ro;
	GRANT SELECT ON ALL TABLES IN SCHEMA public TO sql_agent_ro;
	ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO sql_agent_ro;
EOSQL
