-- SHA-256 of the uploaded bytes. NULL for documents indexed before this migration, since their
-- original bytes were never kept; those are not matched as duplicates.
ALTER TABLE documents ADD COLUMN content_hash TEXT;
CREATE UNIQUE INDEX documents_content_hash ON documents (content_hash)
    WHERE content_hash IS NOT NULL;
