CREATE TABLE IF NOT EXISTS training_assets (
    sha256 TEXT PRIMARY KEY,
    relpath TEXT NOT NULL UNIQUE,
    byte_size INTEGER NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    media_type TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS training_samples (
    id TEXT PRIMARY KEY,
    asset_sha256 TEXT NOT NULL REFERENCES training_assets(sha256),
    source_ref TEXT NOT NULL UNIQUE,
    origin TEXT NOT NULL,
    source_group TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    initial_split TEXT NOT NULL,
    current_annotation_id TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS training_annotations (
    id TEXT PRIMARY KEY,
    sample_id TEXT NOT NULL REFERENCES training_samples(id),
    revision INTEGER NOT NULL,
    category TEXT NOT NULL,
    category_raw TEXT NOT NULL,
    label TEXT NOT NULL,
    label_id INTEGER NOT NULL,
    point_score REAL,
    soft_json TEXT NOT NULL,
    weight REAL NOT NULL,
    label_type TEXT NOT NULL,
    quality_status TEXT NOT NULL,
    approval_status TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(sample_id, revision)
);
CREATE TABLE IF NOT EXISTS training_datasets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    parent_id TEXT REFERENCES training_datasets(id),
    state TEXT NOT NULL,
    manifest_relpath TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    selection_json TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS training_dataset_members (
    dataset_id TEXT NOT NULL REFERENCES training_datasets(id),
    sample_id TEXT NOT NULL REFERENCES training_samples(id),
    annotation_id TEXT NOT NULL REFERENCES training_annotations(id),
    split TEXT NOT NULL CHECK(split IN ('train','val','test')),
    group_key TEXT NOT NULL,
    PRIMARY KEY(dataset_id, sample_id)
);
CREATE TABLE IF NOT EXISTS training_models (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    family TEXT NOT NULL,
    checkpoint_relpath TEXT NOT NULL,
    checkpoint_sha256 TEXT NOT NULL,
    bundle_relpath TEXT NOT NULL,
    protected INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    deleted_at TEXT
);
CREATE TABLE IF NOT EXISTS training_audit (
    id TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS training_imports (
    id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_training_sample_asset ON training_samples(asset_sha256);
CREATE INDEX IF NOT EXISTS idx_training_annotation_sample ON training_annotations(sample_id, revision);
CREATE INDEX IF NOT EXISTS idx_training_annotation_category ON training_annotations(category, label);
CREATE INDEX IF NOT EXISTS idx_training_member_annotation ON training_dataset_members(annotation_id);
