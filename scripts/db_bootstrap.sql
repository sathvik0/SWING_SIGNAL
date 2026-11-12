-- One-time database bootstrap (run as a superuser). Development passwords only.
CREATE ROLE rcp_owner LOGIN PASSWORD 'rcp_owner_dev';
CREATE ROLE rcp_app LOGIN PASSWORD 'rcp_app_dev' NOSUPERUSER NOBYPASSRLS;
CREATE ROLE rcp_system LOGIN PASSWORD 'rcp_system_dev' NOSUPERUSER BYPASSRLS;
CREATE DATABASE receptionist OWNER rcp_owner ENCODING 'UTF8' TEMPLATE template0;
CREATE DATABASE receptionist_test OWNER rcp_owner ENCODING 'UTF8' TEMPLATE template0;
\connect receptionist
CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS btree_gist;
GRANT USAGE ON SCHEMA public TO rcp_app, rcp_system;
GRANT ALL ON SCHEMA public TO rcp_owner;
\connect receptionist_test
CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS btree_gist;
GRANT USAGE ON SCHEMA public TO rcp_app, rcp_system;
GRANT ALL ON SCHEMA public TO rcp_owner;
