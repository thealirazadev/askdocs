-- Keyword index over chunk text, fused with vector search in /ask. Rows are written in the same
-- transaction as their document row and deleted with it. Documents indexed before this migration
-- are filled in from Chroma when the stores are first opened (see app/deps.py).
CREATE VIRTUAL TABLE chunk_search USING fts5(
    text,
    document_id UNINDEXED,
    filename UNINDEXED,
    chunk_index UNINDEXED,
    tokenize = 'porter unicode61'
);
