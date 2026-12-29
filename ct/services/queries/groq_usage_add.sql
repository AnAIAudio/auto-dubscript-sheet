WITH expired AS (
    DELETE FROM dubnote.groq_usage
    WHERE used_at <= %s
)

INSERT INTO dubnote.groq_usage (used_at, audio_seconds)
VALUES (%s, %s);
