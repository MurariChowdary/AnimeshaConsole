CREATE TABLE public.sangam_releases (
    version text PRIMARY KEY,
    installed_at timestamptz NOT NULL DEFAULT now(),
    schema_version integer NOT NULL,
    migration_hashes jsonb NOT NULL,
    backup_id text
);
CREATE INDEX IF NOT EXISTS evidence_links_event_time ON public.evidence_links(event_time);
