-- ============================================================================
-- LS v2 corpus schema contract (Phase 0 frozen, UTF-8)
-- Offline HarmonyOS local-search corpus. Build-time DDL only; shipped DB is
-- opened read-only by the on-device runtime.
-- ============================================================================

PRAGMA journal_mode = OFF;
PRAGMA synchronous = OFF;

-- 构建元数据。必写键：
--   schema_version     = 'ls-v2-1'
--   article_count      = clauses 行数（同时用于 rowid 连续性校验）
--   vector_dim         = '512'
--   bge_model_sha256   = 鸿蒙启动时实际加载的 MindSpore Lite 模型字节 SHA-256
--   vectors_f32_sha256 = vectors.f32 sidecar 的 SHA-256
--   built_at_utc       = ISO-8601 UTC 构建时间
-- 说明：PC 侧 ONNX 模型的独立哈希记入构建清单，不替代上述端侧模型哈希。
CREATE TABLE IF NOT EXISTS corpus_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- 条款主表。
-- rowid: 由 builder 显式分配，从 1 起连续到 article_count，禁止空洞；
--        向量 sidecar 与 FTS 均以该 rowid 为唯一定位键。
-- doc_id: 同一规范（canonical）跨版本保持稳定；不要把版本号塞入 doc_id。
-- article_id: 全库唯一；同一条号跨版本出现时，必须在 article_id 中编码
--        版本区分（例如 doc_id:version_id:art-n），禁止不同版本复用同一 ID。
-- scope_tag: 同版适用范围标记，运行时禁止跨版本/跨适用范围拼接。
-- sha256: 实际存储的 text 按 UTF-8 编码后的字节 SHA-256，用于构建后交叉核对。
CREATE TABLE IF NOT EXISTS clauses (
  rowid INTEGER PRIMARY KEY,
  article_id TEXT NOT NULL UNIQUE,
  doc_id TEXT NOT NULL,
  doc_title TEXT NOT NULL,
  version_id TEXT NOT NULL,
  article_no TEXT NOT NULL,
  chapter TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL,
  pdf_page_start INTEGER NOT NULL DEFAULT -1,
  pdf_pages_all_json TEXT NOT NULL DEFAULT '[]',
  source_url TEXT NOT NULL DEFAULT '',
  sha256 TEXT NOT NULL,
  scope_tag TEXT NOT NULL DEFAULT '',
  defined_terms_json TEXT NOT NULL DEFAULT '[]',
  actions_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_clauses_doc_ver ON clauses(doc_id, version_id);
CREATE INDEX IF NOT EXISTS idx_clauses_article_id ON clauses(article_id);

-- FTS5 词流表。
-- 1. builder 显式写入与 clauses 相同的 rowid，并以单个空格拼接预切词元。
-- 2. PC 建库与鸿蒙查询使用同一词元规则。保留 pc_reference/SearchCore.ts 的基础词流：
--    连续 ASCII 字母/数字整体小写，中文发出单字和相邻双字 Bigram，其他字符分隔。
-- 3. 在基础词流之外，从同一输入按出现顺序追加以下完整保护词元，每处匹配追加一次。
--    匹配前将 Unicode 十进制数字按其数字值映射为 ASCII 0–9（例如 １６ → 16）。
--    条号/章节：第[一二三四五六七八九十百零\d]+[条章节]。
--    保留“第”和结尾的“条/章/节”；中间的数字转为十进制 ASCII，无前导零。
--    不含十、百的数字按逐位拼接（零→0）；含十、百的中文数字按十进制位权转换。
--    例如 第十六条、第一六条、第０１６条 均追加 第16条。
--    小数/多级编号：\d+(?:\.\d+)+。完整保留所有级别与点号，各级前导零照录；
--    例如 3.5、3.5.2、3.05 分别是三个不同的完整词元。
-- 4. unicode61 保留点号和连字符。查询端为预切词元分别加双引号后构造参数化 MATCH，
--    例如绑定 "第16条" 或 "3.5"，让 SQLite 将完整词元按字面值匹配。
-- 5. article_id 用于回表核对（UNINDEXED）。
CREATE VIRTUAL TABLE IF NOT EXISTS clauses_fts USING fts5(
  article_id UNINDEXED,
  tokens,
  tokenize = "unicode61 tokenchars '.-'"
);

-- 关联边表。from_id / to_id 均为 article_id（不是 rowid）。
-- link_type:
--   neighbor    = 同 doc_id、version_id、chapter 内的相邻条款；
--   reference   = 显式引用条款；
--   term_bridge = 低 DF 术语的精确匹配桥接，bridge_term 非空，df_count 为构建期文档频次。
-- UNIQUE 约束禁止同一 from/to/type/bridge_term 重复入边。
CREATE TABLE IF NOT EXISTS clause_links (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  from_id TEXT NOT NULL,
  to_id TEXT NOT NULL,
  link_type TEXT NOT NULL CHECK (link_type IN ('neighbor', 'reference', 'term_bridge')),
  bridge_term TEXT NOT NULL DEFAULT '',
  df_count INTEGER NOT NULL DEFAULT 0,
  UNIQUE(from_id, to_id, link_type, bridge_term)
);
CREATE INDEX IF NOT EXISTS idx_links_from ON clause_links(from_id);
CREATE INDEX IF NOT EXISTS idx_links_type ON clause_links(link_type);

-- ----------------------------------------------------------------------------
-- vectors.f32 sidecar contract (no header, not a SQLite table):
--   * 与 DB 同目录部署；第 rowid 条向量偏移 = (rowid - 1) * 2048 bytes；
--   * 每条 512 维 little-endian Float32，L2 归一化；
--   * 文件大小必须 == article_count * 2048；
--   * 构建后必须核对 vector_dim、article_count、bge_model_sha256
--     （鸿蒙启动实际加载的 MindSpore Lite 模型字节哈希）、vectors_f32_sha256，
--     并逐条核对 (article_id, version_id, sha256) 元数据。
-- ----------------------------------------------------------------------------