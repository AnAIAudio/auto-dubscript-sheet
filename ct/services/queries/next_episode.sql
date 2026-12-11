SELECT
    owner::text,
    slug,
    ep
FROM dubnote.episodes
WHERE state ->> 'status' IN ('queued', 'running')
ORDER BY (state ->> 'status' = 'running') DESC, queued_at
LIMIT 1;
