CREATE TABLE sessions (
  id TEXT PRIMARY KEY,
  workspace TEXT NOT NULL,
  created_at TEXT NOT NULL,
  last_seq INTEGER NOT NULL DEFAULT 0 CHECK(last_seq >= 0),
  workspace_kind TEXT NOT NULL DEFAULT 'directory' CHECK(workspace_kind IN ('directory','scratch','retained')),
  workspace_name TEXT,
  project_rules_path TEXT
);
CREATE TABLE runs (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  parent_run_id TEXT REFERENCES runs(id),
  status TEXT NOT NULL CHECK(status IN
    ('queued','running','waiting_user','waiting_approval','stopping',
     'completed','cancelled','failed','interrupted','needs_review')),
  end_reason TEXT,
  config_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX one_active_run_per_session ON runs(session_id)
  WHERE status IN ('running','waiting_user','waiting_approval','stopping');
CREATE TABLE inputs (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  run_id TEXT REFERENCES runs(id),
  kind TEXT NOT NULL CHECK(kind IN
    ('task','steer','stop','answer','approve','deny','resolve')),
  payload_json TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('queued','applied','rejected')),
  accepted_seq INTEGER NOT NULL,
  applied_seq INTEGER,
  UNIQUE(session_id, accepted_seq)
);
CREATE TABLE steps (
  id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id),
  ordinal INTEGER NOT NULL,
  request_json TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN
    ('request_started','completed','interrupted','failed')),
  usage_json TEXT,
  UNIQUE(run_id, ordinal)
);
CREATE TABLE messages (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  run_id TEXT REFERENCES runs(id),
  step_id TEXT REFERENCES steps(id),
  seq INTEGER NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('system','user','assistant','tool')),
  content_json TEXT NOT NULL,
  interrupted INTEGER NOT NULL DEFAULT 0 CHECK(interrupted IN (0,1)),
  UNIQUE(session_id, seq)
);
CREATE TABLE calls (
  id TEXT PRIMARY KEY,
  step_id TEXT NOT NULL REFERENCES steps(id),
  ordinal INTEGER NOT NULL,
  provider_call_id TEXT NOT NULL,
  tool_name TEXT NOT NULL,
  tool_version TEXT NOT NULL,
  args_json TEXT NOT NULL,
  args_hash TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN
    ('planned','not_started','dispatch_intent','succeeded','failed','cancelled','unknown')),
  effect TEXT NOT NULL CHECK(effect IN ('none','confirmed','unknown')),
  intent_seq INTEGER,
  result_seq INTEGER,
  result_json TEXT,
  UNIQUE(step_id, ordinal),
  UNIQUE(step_id, provider_call_id),
  CHECK(state != 'dispatch_intent' OR intent_seq IS NOT NULL)
);
CREATE TABLE approvals (
  id TEXT PRIMARY KEY,
  call_id TEXT NOT NULL REFERENCES calls(id),
  binding_hash TEXT NOT NULL,
  policy_version TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN
    ('pending','approved','denied','consumed','expired','invalidated')),
  decision_input_id TEXT REFERENCES inputs(id)
);
CREATE TABLE events (
  session_id TEXT NOT NULL REFERENCES sessions(id),
  seq INTEGER NOT NULL,
  run_id TEXT REFERENCES runs(id),
  kind TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY(session_id, seq)
);
CREATE TABLE working_memory (
  session_id TEXT PRIMARY KEY REFERENCES sessions(id),
  version INTEGER NOT NULL CHECK(version > 0),
  content TEXT NOT NULL,
  source_refs_json TEXT NOT NULL,
  updated_seq INTEGER NOT NULL
);
CREATE TABLE artifacts (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  call_id TEXT REFERENCES calls(id),
  relative_path TEXT NOT NULL UNIQUE,
  sha256 TEXT NOT NULL,
  byte_count INTEGER NOT NULL CHECK(byte_count >= 0),
  media_type TEXT NOT NULL,
  metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX artifacts_by_session_hash ON artifacts(session_id, sha256);
PRAGMA user_version = 4;
