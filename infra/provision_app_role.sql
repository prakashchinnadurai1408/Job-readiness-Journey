-- Run as database owner AFTER migrations, in the intended database.
-- Set the login password separately through the deployment secret manager.
-- The application role must not own tables, inherit owner roles, or use BYPASSRLS.
CREATE ROLE journey_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
GRANT USAGE ON SCHEMA public TO journey_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO journey_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO journey_app;
REVOKE ALL ON alembic_version FROM journey_app;
-- Repeat grants for tables introduced in later migrations. Do not grant DDL,
-- ownership, owner membership, or database credentials to browser/BI users.
