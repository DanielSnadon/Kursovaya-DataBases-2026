set -eu

# psql передаёт пароль как SQL-литерал. В SQL-файлах секретов нет.
psql -X -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -v app_password="$APP_DB_PASSWORD" <<'SQL'
CREATE ROLE forge_app LOGIN PASSWORD :'app_password';
SQL

for script in 01_schema.sql 02_migration.sql 03_logic.sql 04_reports.sql 05_grants.sql indexes.sql
do
    psql -X -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -f "/project-db/$script"
done
