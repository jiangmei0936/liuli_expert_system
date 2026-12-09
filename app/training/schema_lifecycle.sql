-- 模型生命周期：候选服务与管理员试评回执（平台侧记录，权威在 controller）
CREATE TABLE IF NOT EXISTS training_candidates (
    id             TEXT PRIMARY KEY,
    model_key      TEXT NOT NULL,
    state          TEXT NOT NULL,
    service_url    TEXT,
    model_id       TEXT,
    model_version  TEXT,
    spec_json      TEXT NOT NULL DEFAULT '{}',
    controller_json TEXT NOT NULL DEFAULT '{}',
    error          TEXT,
    created_by     TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_training_candidates_model ON training_candidates (model_key, state);

CREATE TABLE IF NOT EXISTS training_model_trials (
    id            TEXT PRIMARY KEY,
    candidate_id  TEXT NOT NULL REFERENCES training_candidates (id),
    model_key     TEXT NOT NULL,
    input_sha256  TEXT NOT NULL,
    result_json   TEXT NOT NULL DEFAULT '{}',
    created_by    TEXT,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_training_model_trials_candidate ON training_model_trials (candidate_id, model_key);
