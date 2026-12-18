# LS 电脑版到鸿蒙端离线资料包

`ls-package-1` 使用扩展名 `.lsbundle` 的 ZIP 文件。根目录包含 UTF-8 `manifest.json`、`ls_corpus.db`、`vectors.f32` 和 `originals/` 下的 PDF 原件。清单遵循 [mobile_corpus_package.schema.json](mobile_corpus_package.schema.json)。ZIP 条目使用普通文件、UTF-8 路径和 Store 或 Deflate。路径按清单原样匹配，校验每个条目只出现一次，拒绝额外条目、目录跳转和符号链接。清单本身以外的所有条目都必须有长度和 SHA-256，原件文件名与其 SHA-256 相同。

## 基础库

`corpus_meta.schema_version` 保持 `ls-v2-1`。沿用原有 `clauses`、`clauses_fts` 和 `clause_links`。FTS 的 rowid 和 article_id 与正文逐行相等，条号、小数及多级编号沿用原分词契约。向量为一行 512 个 little-endian float32，按连续 rowid 排列。已有内置库继续走原有入口。带清单的 `single-row` 库也可使用同一读接口，按单段提供可回查原文。

包中 `doc_id + version_id` 与清单 `documents` 一一对应。即使标题相同，也要按该组合找到原件。同一文档的不同版本不得混作一条证据链。外部包要求比对正在使用的 BGE MindSpore 模型哈希，校验 SQLite、术语索引、向量和原件哈希后才发布。任何一项失败时丢弃暂存目录，查询继续使用上一个已验证的资料库。

## 父块和表格

`parent_schema` 为 `ls-parents-1` 时，库包含 [mobile_parent_layout.sql](mobile_parent_layout.sql) 中的三个表。`ls_parent_blocks.parent_id` 使用第一个成员的 article_id，`chapter_path` 是电脑版核实后的完整章节路径。`ls_parent_members` 与 `clauses` 一对一，同一个父块的 `ordinal` 从 0 开始连续递增。父块、成员和表头属于同一份原件和版本。表格行通过 `table_header_rowid` 指向同表表头，表头可来自上一物理页。`is_complete` 直接继承电脑版判定。上下文装不下完整父块时，节选仍可呈现为候选，完整性由实际送入的依据决定。

`kind` 沿用电脑版段落类别。`heading` 和 `table_header` 可补足适用对象或列名。`optical`、`contents`、`page_header` 和 `page_footer` 可辅助导航，不能单独支撑结论。补查优先跟随相同原件与版本中的 `reference` 边，另可用检索词回查全库。

## 原件页和引文

全部物理页码从 1 起算。封面和插页计入物理页数，印刷页码只用于界面辅助定位。原件阅读器需要零基索引时在调用处减 1。`pdf_pages_all_json` 的页码有序且不重复，首项等于 `pdf_page_start`。如原件可回查但偏移未知，保留已有映射的物理页并调用阅读器定位文字。

`ls_pdf_spans` 按条存已证实的物理页范围。`start_utf16` 与 `end_utf16` 是 `clauses.text` 中半开区间的 UTF-16 代码单位偏移。同一个范围只有在原字节固定且页面可核对时才由建包端写入。表格重排或跨页拼接无法唯一归属时，该行可以没有精确范围。查询端在 `pdf_pages_all_json` 上逐页定位已授权的逐字摘录，优先从覆盖摘录起点的页开始。没有实际高亮区域时，界面显示对应原页及定位状态。

运行时只接受本次提供的 source_id。引用必须逐字来自获授权的正文段，并持有该段的文档、版本、位置和原件映射。检索模式、模型取消与超时都允许显示已找到的完整父块及原页入口，待核对状态保留在卡片上。
