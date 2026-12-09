CREATE TABLE IF NOT EXISTS training_jobs (
    id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    mode TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    initial_model_id TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    model_id TEXT,
    result_json TEXT,
    error TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_training_jobs_created ON training_jobs(created_at DESC);
