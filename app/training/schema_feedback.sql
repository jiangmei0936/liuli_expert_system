CREATE TABLE IF NOT EXISTS training_deployments (
    id TEXT PRIMARY KEY,
    model_key TEXT,
    model_id TEXT NOT NULL,
    model_version TEXT NOT NULL,
    service_url TEXT NOT NULL,
    activated_at TEXT NOT NULL,
    deactivated_at TEXT,
    state TEXT NOT NULL,
    provenance_json TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_training_one_active_deployment
ON training_deployments(state) WHERE state='active';
CREATE TABLE IF NOT EXISTS training_predictions (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL,
    source_key TEXT NOT NULL UNIQUE,
    deployment_id TEXT REFERENCES training_deployments(id),
    model_id TEXT,
    model_version TEXT,
    input_sha256 TEXT NOT NULL,
    input_relpath TEXT NOT NULL,
    score_total REAL,
    score_label TEXT NOT NULL,
    label_schema TEXT NOT NULL,
    card_json TEXT NOT NULL,
    source_type TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_training_prediction_item ON training_predictions(item_id,created_at);
CREATE INDEX IF NOT EXISTS idx_training_prediction_deployment ON training_predictions(deployment_id);
CREATE TABLE IF NOT EXISTS training_feedback (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    source_key TEXT NOT NULL UNIQUE,
    review_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    prediction_id TEXT REFERENCES training_predictions(id),
    score_verdict TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_training_feedback_latest ON training_feedback(item_id,user_id,seq);
CREATE INDEX IF NOT EXISTS idx_training_feedback_prediction ON training_feedback(prediction_id);
CREATE TABLE IF NOT EXISTS training_adjudications (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    feedback_id TEXT NOT NULL REFERENCES training_feedback(id),
    state TEXT NOT NULL,
    category TEXT,
    label TEXT,
    point_score REAL,
    reason TEXT NOT NULL,
    sample_id TEXT REFERENCES training_samples(id),
    annotation_id TEXT REFERENCES training_annotations(id),
    actor_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_training_adjudication_feedback ON training_adjudications(feedback_id,seq);
CREATE TABLE IF NOT EXISTS training_reminders (
    id TEXT PRIMARY KEY,
    deployment_id TEXT NOT NULL REFERENCES training_deployments(id),
    snapshot_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    acknowledged_at TEXT,
    acknowledged_by TEXT
);
CREATE TABLE IF NOT EXISTS training_monitor_state (
    deployment_id TEXT PRIMARY KEY REFERENCES training_deployments(id),
    is_alert INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS training_work_groups (
    sample_id TEXT PRIMARY KEY REFERENCES training_samples(id),
    group_key TEXT NOT NULL
);
