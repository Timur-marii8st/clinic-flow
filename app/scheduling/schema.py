DDL = ["CREATE TABLE IF NOT EXISTS room_schedules (room_id TEXT PRIMARY KEY REFERENCES rooms(id), version INTEGER NOT NULL, calendar TEXT NOT NULL, updated_at TEXT NOT NULL)"]
