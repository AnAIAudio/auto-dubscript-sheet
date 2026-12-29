SELECT
    owner::text,
    slug,
    ep
FROM dubnote.episodes AS episode
WHERE state ->> 'status' IN ('queued', 'running')
ORDER BY
    (state ->> 'status' = 'running') DESC,
    COALESCE(
        (
            SELECT MAX((started.state ->> 'started')::double precision)
            FROM dubnote.episodes AS started
            WHERE started.owner = episode.owner AND started.state ? 'started'
        ),
        0
    ),
    queued_at
LIMIT 1;
