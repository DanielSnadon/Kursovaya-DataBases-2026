BEGIN;
-- У существующих PR первая версия. PostgreSQL сохраняет все прежние поля и записи.
ALTER TABLE pull_requests ADD COLUMN revision integer NOT NULL DEFAULT 1;
ALTER TABLE pull_requests ADD CONSTRAINT positive_revision CHECK (revision > 0);
COMMIT;
