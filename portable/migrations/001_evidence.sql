CREATE TABLE IF NOT EXISTS public.evidence (
    path text PRIMARY KEY,
    captured_at timestamptz NOT NULL,
    mime text NOT NULL,
    size_bytes bigint NOT NULL CHECK (size_bytes = octet_length(content)),
    sha256 text NOT NULL CHECK (length(sha256)=64),
    content bytea NOT NULL,
    CHECK (sha256=encode(sha256(content),'hex'))
);
CREATE INDEX IF NOT EXISTS evidence_capture ON evidence(captured_at);
CREATE INDEX IF NOT EXISTS evidence_digest ON evidence(sha256);
CREATE TABLE IF NOT EXISTS public.cache_schema (
    source text PRIMARY KEY,
    ddl jsonb NOT NULL,
    changed_at timestamptz DEFAULT now()
);
CREATE TABLE IF NOT EXISTS public.evidence_links (
    source text NOT NULL, relation_name text NOT NULL, record_id bigint NOT NULL,
    field text NOT NULL, path text NOT NULL, camera_id text, event_time text,
    PRIMARY KEY(source,relation_name,record_id,field)
);
CREATE INDEX IF NOT EXISTS evidence_lookup ON evidence_links(path);
CREATE INDEX IF NOT EXISTS evidence_camera ON evidence_links(camera_id,event_time);
CREATE TABLE IF NOT EXISTS public.sangam_versions(version integer PRIMARY KEY, applied_at timestamptz DEFAULT now());
INSERT INTO sangam_versions(version) VALUES (1) ON CONFLICT DO NOTHING;
