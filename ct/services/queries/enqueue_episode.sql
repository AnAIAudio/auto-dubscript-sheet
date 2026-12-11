UPDATE dubnote.episodes SET
    state = state || '{"status":"queued"}',
    queued_at = now()
WHERE owner = %s AND slug = %s AND ep = %s;
