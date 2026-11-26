PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS sync_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,                    -- 'wechat' | 'feishu'
    chat_name TEXT NOT NULL,
    chat_type TEXT NOT NULL DEFAULT 'unknown', -- 'dm' | 'group' | 'bot' | 'unknown'
    aliases_json TEXT NOT NULL DEFAULT '[]',
    last_opened_at TEXT,
    last_message_at TEXT,
    last_sender_role TEXT,                   -- 'me' | 'other' | 'system'
    last_sidebar_preview TEXT,
    last_sidebar_time TEXT,
    last_sidebar_seen_at TEXT,
    has_unopened_update INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(source, chat_name)
);

CREATE INDEX IF NOT EXISTS idx_sessions_source_msg ON sessions(source, last_message_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_unopened ON sessions(has_unopened_update, last_sidebar_seen_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,                    -- 'wechat' | 'feishu'
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    sender_role TEXT NOT NULL,               -- 'me' | 'other' | 'system'
    sender_name TEXT,
    content TEXT NOT NULL,
    normalized_content TEXT NOT NULL,
    msg_type TEXT NOT NULL DEFAULT 'text',   -- 'text' | 'file' | 'link' | 'voice' | 'card'
    observed_at TEXT NOT NULL,
    chat_time_hint TEXT,
    source_frame_id INTEGER,
    seen_count INTEGER NOT NULL DEFAULT 1,
    dedup_hash TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_session_time ON messages(session_id, observed_at ASC, id ASC);
CREATE INDEX IF NOT EXISTS idx_messages_source_time ON messages(source, observed_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_dedup ON messages(session_id, dedup_hash);

CREATE TABLE IF NOT EXISTS local_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,                    -- 'wechat_file' | 'chrome_download'
    abs_path TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    ext TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    mtime TEXT NOT NULL,
    source_url TEXT,
    indexed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_local_files_mtime ON local_files(mtime DESC);
CREATE INDEX IF NOT EXISTS idx_local_files_ext ON local_files(ext);

CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,                    -- 'wechat' | 'feishu' | 'chrome'
    session_id INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
    display_name TEXT NOT NULL,
    size_hint TEXT,
    local_path TEXT,
    source_url TEXT,
    ext TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER,
    file_mtime TEXT,
    status TEXT NOT NULL DEFAULT 'matched',  -- 'matched' | 'not_downloaded_locally' | 'ambiguous'
    match_confidence REAL NOT NULL DEFAULT 0.0,
    observed_at TEXT NOT NULL,
    UNIQUE(message_id, display_name)
);

CREATE INDEX IF NOT EXISTS idx_artifacts_session ON artifacts(session_id, observed_at DESC);
CREATE INDEX IF NOT EXISTS idx_artifacts_path ON artifacts(local_path);

CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,                    -- 'feishu_doc' | 'chrome' | 'wechat_article' | 'wechat_miniprogram'
    title TEXT NOT NULL,
    author_or_domain TEXT,
    url TEXT,
    content_excerpt TEXT NOT NULL DEFAULT '',
    dwell_seconds INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    source_frame_id INTEGER,
    dedup_key TEXT NOT NULL UNIQUE
);

CREATE INDEX IF NOT EXISTS idx_readings_source_time ON readings(source, last_seen_at DESC);

CREATE TABLE IF NOT EXISTS activities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,                    -- 'wechat' | 'feishu' | 'chrome' | 'wechat_article' | 'wechat_miniprogram'
    app_name TEXT NOT NULL,
    subject TEXT NOT NULL,                   -- chat name / domain / doc title
    category TEXT NOT NULL DEFAULT 'uncategorized',
    url TEXT,
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    duration_seconds INTEGER NOT NULL DEFAULT 0,
    frame_count INTEGER NOT NULL DEFAULT 1,
    last_frame_id INTEGER
);

CREATE INDEX IF NOT EXISTS idx_activities_time ON activities(start_at DESC);
CREATE INDEX IF NOT EXISTS idx_activities_source_subj ON activities(source, subject);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    file_path TEXT NOT NULL UNIQUE,
    summary TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
