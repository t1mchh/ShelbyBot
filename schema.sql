PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    value INTEGER NOT NULL,
    PRIMARY KEY (guild_id, key)
);

CREATE TABLE IF NOT EXISTS sbor_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    message_id INTEGER,
    role_id INTEGER NOT NULL,
    event TEXT NOT NULL,
    event_time TEXT NOT NULL,
    created_by INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS sbor_responses (
    event_id INTEGER NOT NULL REFERENCES sbor_events(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL,
    response TEXT NOT NULL CHECK(response IN ('yes','no')),
    updated_at TEXT NOT NULL,
    PRIMARY KEY(event_id,user_id)
);
CREATE INDEX IF NOT EXISTS idx_sbor_events_message ON sbor_events(message_id);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    author_id INTEGER NOT NULL,
    nickname TEXT NOT NULL,
    work TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    message_id INTEGER,
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','approved','rejected','paid')),
    paid_by INTEGER,
    paid_at TEXT,
    reviewed_by INTEGER,
    reviewed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_reports_status ON reports(status);
CREATE TABLE IF NOT EXISTS warnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_warnings_member ON warnings(guild_id,user_id,id DESC);
CREATE TABLE IF NOT EXISTS temporary_voice_channels (
    channel_id INTEGER PRIMARY KEY,
    guild_id INTEGER NOT NULL,
    owner_id INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    thread_id INTEGER,
    status TEXT NOT NULL CHECK(status IN ('creating','open','closed','failed')),
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_open_application_per_user
    ON applications(guild_id,user_id) WHERE status IN ('creating','open');
