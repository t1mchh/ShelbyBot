PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS command_access (
 guild_id INTEGER NOT NULL, command TEXT NOT NULL, role_id INTEGER NOT NULL,
 PRIMARY KEY(guild_id,command,role_id)
);
CREATE TABLE IF NOT EXISTS event_overrides (
 guild_id INTEGER NOT NULL, event_key TEXT NOT NULL, name TEXT NOT NULL, clock TEXT NOT NULL,
 days TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,
 PRIMARY KEY(guild_id,event_key)
);
CREATE TABLE IF NOT EXISTS workoff_requests (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
 description TEXT NOT NULL, proof_url TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending'
 CHECK(status IN ('pending','approved','rejected')), reviewer_id INTEGER, review_note TEXT,
 created_at TEXT NOT NULL, reviewed_at TEXT, warning_id INTEGER NOT NULL, message_id INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_workoff_pending ON workoff_requests(guild_id,user_id) WHERE status='pending';
CREATE TABLE IF NOT EXISTS member_name_history (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
 old_name TEXT NOT NULL, new_name TEXT NOT NULL, changed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS treasury_log (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
 amount INTEGER NOT NULL CHECK(amount>0), type TEXT NOT NULL CHECK(type IN ('income','expense')),
 reason TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS warehouse_log (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
 item_name TEXT NOT NULL, qty INTEGER NOT NULL CHECK(qty>0), action TEXT NOT NULL CHECK(action IN ('in','out')),
 reason TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_treasury_guild ON treasury_log(guild_id,id);
CREATE INDEX IF NOT EXISTS idx_warehouse_guild ON warehouse_log(guild_id,id);
CREATE INDEX IF NOT EXISTS idx_names_user ON member_name_history(guild_id,user_id,id);

CREATE TABLE IF NOT EXISTS voice_activity_minutes (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    minute INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id, minute)
);
CREATE INDEX IF NOT EXISTS idx_voice_activity_period ON voice_activity_minutes(guild_id, minute);

CREATE TABLE IF NOT EXISTS reminder_cards (
    guild_id INTEGER NOT NULL,
    occurrence TEXT NOT NULL,
    channel_id INTEGER NOT NULL,
    message_id INTEGER,
    starts_at TEXT NOT NULL,
    event_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'upcoming' CHECK(status IN ('upcoming','started','won','lost')),
    resolved_by INTEGER,
    resolved_at TEXT,
    PRIMARY KEY(guild_id, occurrence)
);
CREATE INDEX IF NOT EXISTS idx_reminder_cards_pending ON reminder_cards(guild_id,status,starts_at);
CREATE TABLE IF NOT EXISTS weekly_summaries (
    guild_id INTEGER NOT NULL,
    week_start TEXT NOT NULL,
    message_id INTEGER,
    PRIMARY KEY(guild_id,week_start)
);

CREATE TABLE IF NOT EXISTS scheduled_reminders (
    guild_id INTEGER NOT NULL,
    occurrence TEXT NOT NULL,
    PRIMARY KEY (guild_id, occurrence)
);

CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    value INTEGER NOT NULL,
    PRIMARY KEY (guild_id, key)
);
CREATE TABLE IF NOT EXISTS guild_text_settings (
    guild_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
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
CREATE TABLE IF NOT EXISTS temporary_voice_rank_gates (
    channel_id INTEGER PRIMARY KEY REFERENCES temporary_voice_channels(channel_id) ON DELETE CASCADE,
    connect_snapshot TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    rp_name TEXT NOT NULL,
    static_id TEXT NOT NULL,
    rank_num INTEGER NOT NULL CHECK(rank_num BETWEEN 1 AND 9),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
    staff_message_id INTEGER,
    reviewer_id INTEGER,
    review_claim_id INTEGER,
    rejection_reason TEXT,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_pending_application_per_user
    ON applications(guild_id,user_id) WHERE status='pending';
