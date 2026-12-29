CREATE SCHEMA IF NOT EXISTS dubnote;

CREATE TABLE IF NOT EXISTS dubnote.logins (
    browser text PRIMARY KEY,
    state text NOT NULL,
    expires double precision NOT NULL
);

CREATE TABLE IF NOT EXISTS dubnote.sessions (
    token text PRIMARY KEY,
    user_id uuid NOT NULL,
    name text NOT NULL,
    expires double precision NOT NULL
);

CREATE TABLE IF NOT EXISTS dubnote.shows (
    owner uuid NOT NULL,
    slug text NOT NULL,
    profile jsonb NOT NULL DEFAULT '{}',
    status jsonb NOT NULL DEFAULT '{}',
    files jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (owner, slug)
);

CREATE TABLE IF NOT EXISTS dubnote.episodes (
    owner uuid NOT NULL,
    slug text NOT NULL,
    ep integer NOT NULL,
    state jsonb NOT NULL,
    files jsonb NOT NULL DEFAULT '{}',
    stats jsonb,
    queued_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner, slug, ep),
    FOREIGN KEY (owner, slug) REFERENCES dubnote.shows
);

CREATE UNIQUE INDEX IF NOT EXISTS one_waiting_episode ON dubnote.episodes (
    owner, slug
)
WHERE state ->> 'status' = 'waiting';

CREATE INDEX IF NOT EXISTS runnable_episodes ON dubnote.episodes (queued_at)
WHERE state ->> 'status' IN ('queued', 'running');

CREATE TABLE IF NOT EXISTS dubnote.review_history (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner uuid NOT NULL,
    slug text NOT NULL,
    ep integer NOT NULL,
    action text NOT NULL,
    detail jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (owner, slug, ep) REFERENCES dubnote.episodes
);

CREATE TABLE IF NOT EXISTS dubnote.claude_usage (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner uuid NOT NULL,
    slug text,
    ep integer,
    step text NOT NULL,
    model text NOT NULL,
    input_tokens integer NOT NULL,
    cache_write_tokens integer NOT NULL,
    cache_read_tokens integer NOT NULL,
    output_tokens integer NOT NULL,
    cost_usd numeric(12, 6),
    turns integer,
    duration_ms integer,
    succeeded boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS claude_usage_owner_created ON dubnote.claude_usage (
    owner, created_at DESC
);

CREATE TABLE IF NOT EXISTS dubnote.groq_usage (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    used_at double precision NOT NULL,
    audio_seconds double precision NOT NULL
);

CREATE INDEX IF NOT EXISTS groq_usage_used_at ON dubnote.groq_usage (used_at);
