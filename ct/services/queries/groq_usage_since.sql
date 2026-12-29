SELECT
    used_at,
    audio_seconds
FROM dubnote.groq_usage
WHERE used_at > %s
ORDER BY used_at;
