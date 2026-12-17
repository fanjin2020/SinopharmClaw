-- PostgreSQL 可选索引。由数据库管理员预先安装 vector 扩展，随后在事务外单独运行。
-- JSON 仍是唯一写入来源，SQLite 和没有扩展的实例沿用原有的受限内存检索。
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_sc_router_anchor_cosine
    ON sc_dispatch_anchors USING hnsw
    (((embedding_json::text)::vector(512)) vector_cosine_ops)
    WHERE active AND json_array_length(embedding_json) = 512;
