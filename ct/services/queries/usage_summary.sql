SELECT
    slug,
    ep,
    step,
    model,
    COUNT(*),
    COUNT(*) FILTER (WHERE NOT succeeded),
    SUM(input_tokens),
    SUM(cache_write_tokens),
    SUM(cache_read_tokens),
    SUM(output_tokens),
    SUM(cost_usd)
FROM dubnote.claude_usage
WHERE
    owner = %s
    AND (%s::text IS NULL OR slug = %s::text)
    AND (%s::integer IS NULL OR ep = %s::integer)
GROUP BY slug, ep, step, model
ORDER BY slug NULLS LAST, ep NULLS LAST, MIN(created_at);
