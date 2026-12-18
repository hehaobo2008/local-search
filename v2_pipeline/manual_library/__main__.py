"""PC entry point for indexing local handbooks and finding their original evidence."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from ..builder.hash_utils import sha256_file
from ..eval.local_model import ModelUnavailable, local_gguf_client
from . import default_library
from .catalog import Catalog, ingest


def _reader_args(parser):
    parser.add_argument("--reader", choices=("parent", "intent", "legacy"), default="parent",
                        help="默认按完整条节核对，可选先定位操作或使用逐条规则检索")
    parser.add_argument("--model", default="qwen2.5:7b", help="已安装的本机问答模型")
    parser.add_argument("--tokenizer", type=Path, help="问答模型用来计算上下文长度的 tokenizer.json")
    parser.add_argument("--reranker-dir", type=Path, help="本机 ONNX 精排模型目录")
    parser.add_argument("--context", type=int, default=8192, help="完整条节核对使用的上下文 token 数")


def _parent_reader(args):
    if args.reader == "legacy":
        return None
    from .parent_reader import ParentReader
    reranker = None
    if args.reranker_dir:
        from .reranker import CrossEncoder
        reranker = CrossEncoder(args.reranker_dir)
    if args.reader == "intent":
        from .intent_reader import IntentReader
        return IntentReader(args.tokenizer, reranker)
    return ParentReader(args.tokenizer, reranker, condition_witnesses=True)


def local_answer_client(model, reader=None, context=8192):
    try:
        client, _ = local_gguf_client(model, "manual_answer")
    except ModelUnavailable:
        if reader:
            return None
        raise
    if reader:
        client.num_ctx = context
    return client


def _args(argv):
    parser = argparse.ArgumentParser(description="LS 电脑离线手册库")
    parser.add_argument("--library", type=Path, default=default_library(), help="索引与原件保存目录")
    parser.add_argument("--bge-dir", help="本机 BGE 模型目录")
    parser.add_argument("--json", action="store_true", help="输出可供其他程序读取的 JSON")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("ingest", help="导入手册或发布新版")
    build.add_argument("file", type=Path)
    build.add_argument("--doc-key", help="逻辑文档标识。重用标识可发布同一份手册的新版")
    extraction = build.add_mutually_exclusive_group()
    extraction.add_argument("--model", help="使用已安装的本地模型逐段抽取规则")
    extraction.add_argument("--source-only", action="store_true", help="建立原文、关键词和向量索引，查询时再核对规则")
    extraction.add_argument("--context-paths", action="store_true", help="使用原文章节路径建库（默认）")
    extraction.add_argument("--context-model", help="使用已安装的本机模型，从父块原文提取检索短语")
    extraction.add_argument("--context-translation-dir", type=Path, help="本机英译简中模型目录，为英文段落增加检索词")
    desktop = commands.add_parser("desktop", help="打开电脑端手册检索窗口")
    _reader_args(desktop)
    desktop.add_argument("--context-translation-dir", type=Path, help="导入时使用的本机英译简中模型目录")
    commands.add_parser("list", help="查看当前索引中的手册和版本")
    search = commands.add_parser("search", help="查找原文依据")
    search.add_argument("question")
    search.add_argument("--doc-key")
    search.add_argument("--limit", type=int, default=8)
    answer = commands.add_parser("ask", help="按问题找出共同支撑结论的原文；省略问题可连续提问")
    answer.add_argument("question", nargs="?")
    answer.add_argument("--doc-key")
    _reader_args(answer)
    show = commands.add_parser("show", help="按依据编号回看原条文与出处")
    show.add_argument("article_id")
    show.add_argument("--open", action="store_true", help="用电脑的默认阅读器打开该版本原件")
    return parser.parse_args(argv)


def _emit(value, json_output, lines):
    if json_output:
        print(json.dumps(value, ensure_ascii=False), flush=True)
    else:
        print("\n".join(lines), flush=True)


def _render(result):
    from .answers import group_answer_lines
    yield "问题　" + result["query"]
    if not result["groups"]:
        yield result["notice"]
        for row in result["candidates"][:3]:
            yield f'相关原文　{row["doc_title"]} {row["locator"]}　{row["article_id"]}'
        return
    for group in result["groups"]:
        yield group["scenario_label"]
        yield from group_answer_lines(group)
        for item in group["items"]:
            yield f'[{item["source_id"]}] {item["role_tag"]}　{item["locator"]}　{item["article_id"]}'
            if item.get("segments"):
                yield from (f'[{s["key"]}] {s["quote"]}' for s in item["segments"])
            else:
                yield item["snippet"]


def _open_original(row):
    path = Path(row["original_file"])
    if not path.is_file() or sha256_file(path) != row["source_sha256"]:
        raise ValueError("保存的原件与该版本指纹不一致")
    if os.name == "nt":
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


def main(argv=None):
    args = _args(argv)
    try:
        if args.command == "desktop":
            from .desktop import launch
            reader = _parent_reader(args)
            if args.context_translation_dir is not None and reader is None:
                raise ValueError("本机检索翻译用于按原文核对的 parent 或 intent 阅读模式")
            launch(args.library, args.bge_dir, reader=reader, model=args.model, context=args.context,
                   translation_dir=args.context_translation_dir)
            return 0
        if args.command == "ingest":
            from .index_context import IndexContext

            index_context = None
            client, digest = None, None
            if args.model:
                client, digest = local_gguf_client(args.model, "manual_index")
            elif args.context_model:
                index_context = IndexContext(*local_gguf_client(args.context_model, "manual_index"))
            elif args.context_translation_dir is not None:
                from .localized_index import LocalizedIndexContext

                index_context = LocalizedIndexContext(args.context_translation_dir)
            elif not args.source_only:
                index_context = IndexContext()
            path = args.file.expanduser().resolve()
            doc_key = args.doc_key or os.path.normcase(str(path))
            def progress(done, total):
                if not args.json and (done == 1 or done % 10 == 0 or done == total):
                    print(f"正在读取新段落　{done}/{total}", file=sys.stderr, flush=True)
            result = ingest(args.library, path, doc_key, client, digest, bge_dir=args.bge_dir,
                            progress=progress, index_context=index_context)
            _emit(result, args.json, [f'{"已复用" if result["reused"] else "已入库"}　{result["doc_title"]}',
                  f'文档　{result["doc_key"]}', f'版本　{result["version_id"]}',
                  f'原文片段　{result["article_count"]}　逐字规则　{result["rule_count"]}　关联　{result["link_count"]}'])
            return 0
        catalog = Catalog(args.library, bge_dir=args.bge_dir)
        try:
            if args.command == "list":
                rows = catalog.documents()
                _emit(rows, args.json, [f'{r["doc_key"]}　{r["doc_title"]}　{r["article_count"]} 段　{r["version_id"]}' for r in rows]
                      or ["库中尚无手册。"])
            elif args.command == "show":
                row = catalog.get(args.article_id)
                if row is None:
                    raise ValueError("未找到这个依据编号")
                _emit(row, args.json, [f'{row["doc_title"]}　{row["locator"]}', row["text"],
                                      "版本　" + row["version_id"], "原件　" + row["original_file"]])
                if args.open:
                    _open_original(row)
            elif args.command == "search":
                if not args.question.strip() or not 1 <= args.limit <= 99:
                    raise ValueError("需要非空查询，条数范围为 1 至 99")
                rows = catalog.search(args.question, limit=args.limit, doc_key=args.doc_key)
                lines = [f'{r["doc_title"]}　{r["locator"]}　{r["article_id"]}\n{r["text"]}' for r in rows]
                _emit(rows, args.json, lines or ["未找到条文。"])
            else:
                from .answers import ask
                reader = _parent_reader(args)
                client = local_answer_client(args.model, reader, args.context)
                if reader:
                    ask = reader.ask
                if args.question is None and sys.stdin.isatty():
                    print("每行输入一个问题，Ctrl+C 退出。", file=sys.stderr)
                queries = [args.question] if args.question is not None else sys.stdin
                for question in queries:
                    if not question.strip() and args.question is None:
                        continue
                    with catalog.read_view():
                        result = ask(catalog, client, question, args.doc_key)
                    _emit(result, args.json, _render(result))
        finally:
            catalog.close()
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print("处理失败　" + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
