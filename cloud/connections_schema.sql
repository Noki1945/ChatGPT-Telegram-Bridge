CREATE TABLE IF NOT EXISTS user_connections(user_id INTEGER PRIMARY KEY,id TEXT NOT NULL,provider TEXT NOT NULL,model TEXT NOT NULL,catalog TEXT NOT NULL DEFAULT '[]',secret TEXT NOT NULL DEFAULT '',grant_epoch TEXT,created INTEGER NOT NULL,options TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS connection_sessions(token_hash TEXT PRIMARY KEY,user_id INTEGER NOT NULL,channel TEXT NOT NULL,expires INTEGER NOT NULL,used INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS connection_sessions_expiry ON connection_sessions(expires);
CREATE TABLE IF NOT EXISTS connection_attempts(user_id INTEGER PRIMARY KEY,count INTEGER NOT NULL,reset INTEGER NOT NULL);
