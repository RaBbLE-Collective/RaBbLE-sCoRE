-- MCP OAuth (grimoire_mcp.py / mcp_oauth.py): the Collective MCP is its own OAuth 2.1 authorization server.
-- Clients register themselves (RFC 7591, public clients, PKCE S256). Codes and refresh tokens are stored as sha256 only.
-- A refresh token is single use and rotates; presenting a used one revokes its family. Portable SQL (SQLite and Postgres).
CREATE TABLE mcp_clients (
    client_id     TEXT PRIMARY KEY,
    client_name   TEXT NOT NULL DEFAULT '',
    redirect_uris TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE mcp_codes (
    code_hash      TEXT PRIMARY KEY,
    client_id      TEXT NOT NULL,
    user_id        TEXT NOT NULL,
    redirect_uri   TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    expires_at     TEXT NOT NULL,
    used           INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE mcp_refresh (
    token_hash TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    client_id  TEXT NOT NULL,
    family_id  TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used       INTEGER NOT NULL DEFAULT 0,
    revoked    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX mcp_refresh_user ON mcp_refresh (user_id);
CREATE INDEX mcp_refresh_family ON mcp_refresh (family_id);
