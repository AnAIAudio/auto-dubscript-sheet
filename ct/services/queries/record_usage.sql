INSERT INTO
    dubnote.claude_usage (
        owner, slug, ep, step, model, input_tokens, cache_write_tokens,
        cache_read_tokens,
        output_tokens,
        cost_usd,
        turns,
        duration_ms,
        succeeded
    )
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
