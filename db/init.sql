-- Runs once when the PostgreSQL container is first created (docker-compose mounts it).
-- Read-only role used by the agent's read tools. The application grants it SELECT on
-- customers and complaints only (see app/db.py), never on users, approvals or the audit log.
CREATE ROLE agent_ro LOGIN PASSWORD 'agent_ro_pw';
GRANT CONNECT ON DATABASE enterpriseflow TO agent_ro;
GRANT USAGE ON SCHEMA public TO agent_ro;
