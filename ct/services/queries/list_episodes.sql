SELECT
    slug,
    ep,
    state ->> 'status',
    stats,
    ARRAY(
        SELECT SUBSTR(name, 5)
        FROM JSONB_OBJECT_KEYS(files) AS name
        WHERE name LIKE 'out/%%.xlsx'
        ORDER BY name
    )
FROM dubnote.episodes
WHERE owner = %s AND state ->> 'status' <> 'waiting'
ORDER BY queued_at, slug, ep;
