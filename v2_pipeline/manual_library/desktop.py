"""Native desktop interface for the offline manual library."""

from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
from collections import Counter
from pathlib import Path
from tkinter import filedialog, ttk

from ..eval.local_model import local_gguf_client
from .answers import ask, group_answer_lines
from .catalog import Catalog, ingest
from .index_context import IndexContext


def _reader(parent, height):
    frame = ttk.Frame(parent)
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(0, weight=1)
    text = tk.Text(frame, wrap="word", height=height, font="TkTextFont", relief="solid",
                   borderwidth=1, padx=8, pady=6, state="disabled")
    scroll = ttk.Scrollbar(frame, command=text.yview)
    text.configure(yscrollcommand=scroll.set)
    text.grid(row=0, column=0, sticky="nsew")
    scroll.grid(row=0, column=1, sticky="ns")
    return frame, text


def _display(widget, text, highlight="", segment=None):
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    if segment is not None and text[segment["start"]:segment["end"]] == segment["quote"]:
        start, end = segment["start"], segment["end"]
        widget.insert("end-1c", text[:start])
        widget.insert("end-1c", text[start:end], ("quote",))
        widget.insert("end-1c", text[end:], ())
        widget.see("quote.first")
    else:
        widget.insert("1.0", text)
    if highlight and segment is None:
        pos = widget.search(highlight, "1.0", stopindex="end", exact=True)
        if pos:
            widget.tag_add("quote", pos, f"{pos}+{len(highlight)}c")
            widget.see(pos)
    widget.configure(state="disabled")


class _Window:
    def __init__(self, root, library, bge_dir, reader=None, model="qwen2.5:7b", context=8192, translation_dir=None):
        self.reader, self.model, self.context = reader, model, context
        self.translation_dir = translation_dir
        self.parent_blocks = {}
        self.root = root
        self.library, self.bge_dir = Path(library), bge_dir
        self.catalog = None
        self.events = queue.Queue()
        self.closed = threading.Event()
        self.busy = False
        self.documents = []
        self.items = {}
        self.group_items = []
        self.review_items = []
        self.showing_review = False
        root.title("LS 离线手册库")
        root.geometry("860x670")
        root.minsize(590, 480)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        main = ttk.Frame(root, padding=14)
        main.grid(sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(5, weight=1)
        main.rowconfigure(7, weight=2)

        toolbar = ttk.Frame(main)
        toolbar.columnconfigure(1, weight=1)
        toolbar.grid(row=0, column=0, sticky="ew")
        ttk.Label(toolbar, text="搜索范围").grid(row=0, column=0, padx=(0, 8))
        self.scope = ttk.Combobox(toolbar, state="readonly", values=["全部手册"])
        self.scope.current(0)
        self.scope.grid(row=0, column=1, sticky="ew")
        self.scope.bind("<<ComboboxSelected>>", lambda _: self._scope_changed())
        self.import_button = ttk.Button(toolbar, text="导入手册…", command=lambda: self._pick(False))
        self.update_button = ttk.Button(toolbar, text="更新此手册…", command=lambda: self._pick(True))
        self.import_button.grid(row=0, column=2, padx=(10, 4))
        self.update_button.grid(row=0, column=3)

        query = ttk.Frame(main)
        query.grid(row=1, column=0, sticky="ew", pady=12)
        query.columnconfigure(1, weight=1)
        ttk.Label(query, text="问题").grid(row=0, column=0, padx=(0, 8))
        self.question = ttk.Entry(query)
        self.question.grid(row=0, column=1, sticky="ew")
        self.question.bind("<Return>", lambda _: self._query(with_answer=True))
        self.ask_button = ttk.Button(query, text="查找依据", command=lambda: self._query(with_answer=True))
        self.ask_button.grid(row=0, column=2, padx=(8, 0))
        self.search_button = ttk.Button(query, text="搜原文", command=lambda: self._query(with_answer=False))
        self.search_button.grid(row=0, column=3, padx=(4, 0))

        self.result_title = ttk.Label(main, text="结论")
        self.result_title.grid(row=2, column=0, sticky="w")
        frame, self.summary = _reader(main, 4)
        frame.grid(row=3, column=0, sticky="nsew", pady=(4, 8))
        list_bar = ttk.Frame(main)
        list_bar.grid(row=4, column=0, sticky="ew")
        list_bar.columnconfigure(0, weight=1)
        self.list_title = ttk.Label(list_bar, text="依据条文")
        self.list_title.grid(row=0, column=0, sticky="w")
        self.review_toggle = ttk.Button(list_bar, command=self._toggle_review)
        self.review_toggle.grid(row=0, column=1)
        self.review_toggle.grid_remove()
        table = ttk.Frame(main)
        table.grid(row=5, column=0, sticky="nsew", pady=(4, 8))
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        self.evidence = ttk.Treeview(table, columns=("source", "role", "title", "location"),
                                     show="headings", selectmode="browse", height=5)
        for key, label, width, stretch in (("source", "编号", 52, False), ("role", "作用", 110, False),
                                           ("title", "手册", 230, True), ("location", "出处", 220, True)):
            self.evidence.heading(key, text=label)
            self.evidence.column(key, width=width, minwidth=40, stretch=stretch)
        scroll = ttk.Scrollbar(table, command=self.evidence.yview)
        self.evidence.configure(yscrollcommand=scroll.set)
        self.evidence.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self.evidence.bind("<<TreeviewSelect>>", lambda _: self._show_item())
        self.evidence.bind("<Return>", lambda _: self._open())

        detail_bar = ttk.Frame(main)
        detail_bar.grid(row=6, column=0, sticky="ew")
        detail_bar.columnconfigure(0, weight=1)
        self.location = ttk.Label(detail_bar, text="条文原文")
        self.location.grid(row=0, column=0, sticky="w")
        self.open_button = ttk.Button(detail_bar, text="打开该版本原件", command=self._open)
        self.open_button.grid(row=0, column=1)
        frame, self.original = _reader(main, 6)
        self.original.tag_configure("quote", background="#fff0b3")
        frame.grid(row=7, column=0, sticky="nsew", pady=(4, 8))
        footer = ttk.Frame(main)
        footer.grid(row=8, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        self.status = tk.StringVar(root)
        ttk.Label(footer, textvariable=self.status, wraplength=560).grid(row=0, column=0, sticky="w")
        self.progress = ttk.Progressbar(footer, length=140)
        self.progress.grid(row=0, column=1)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.poll = root.after(60, self._receive)
        self._start("正在打开手册库…", lambda: self._catalog().documents(), self._loaded)

    def _catalog(self):
        # Called only by workers. Reuse the query encoder between questions.
        if self.catalog is None:
            self.catalog = Catalog(self.library, bge_dir=self.bge_dir)
        return self.catalog

    def _selected_key(self):
        pos = self.scope.current() - 1
        return self.documents[pos]["doc_key"] if 0 <= pos < len(self.documents) else None

    def _controls(self):
        for button, enabled in ((self.import_button, True), (self.update_button, self._selected_key() is not None),
                                (self.ask_button, bool(self.documents)), (self.search_button, bool(self.documents)),
                                (self.review_toggle, bool(self.review_items)),
                                (self.open_button, bool(self.evidence.selection()))):
            button.configure(state="normal" if enabled and not self.busy else "disabled")
        self.scope.configure(state="disabled" if self.busy else "readonly")

    def _start(self, message, work, finish):
        if self.busy or self.closed.is_set():
            return
        self.busy = True
        self._controls()
        self.status.set(message)
        self.progress.grid()
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)

        def run():
            try:
                self.events.put(("done", finish, work()))
            except Exception as exc:
                self.events.put(("error", None, str(exc)))
            finally:
                if self.closed.is_set() and self.catalog is not None:
                    self.catalog.close()

        threading.Thread(target=run, name="LS-manual-worker").start()

    def _receive(self):
        while not self.closed.is_set():
            try:
                kind, finish, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                done, total = value
                self.progress.stop()
                self.progress.configure(mode="determinate", maximum=max(total, 1), value=done)
                self.status.set(f"正在建库　已处理 {done} / {total} 段")
                continue
            if kind == "preview":
                self._answered(value)
                self.status.set("已找到候选原文，正在核对所问事项。")
                continue
            self.busy = False
            self.progress.stop()
            self.progress.grid_remove()
            if kind == "error":
                self.status.set("处理失败　" + value)
            else:
                finish(value)
            self._controls()
        if not self.closed.is_set():
            self.poll = self.root.after(60, self._receive)

    def _loaded(self, documents, selected=None):
        self.documents = documents
        counts = Counter(d["doc_title"] for d in documents)
        labels = ["全部手册"] + [d["doc_title"] if counts[d["doc_title"]] == 1 else
                                 f'{d["doc_title"]}　{d["doc_key"]}' for d in documents]
        self.scope.configure(values=labels)
        self.scope.current(next((n for n, d in enumerate(documents, 1) if d["doc_key"] == selected), 0))
        self.status.set(f"库中有 {len(documents)} 份手册" if documents else "选择“导入手册”开始建库。")

    def _scope_changed(self):
        self.group_items.clear()
        self.review_items.clear()
        self.showing_review = False
        self.parent_blocks = {}
        self.review_toggle.grid_remove()
        self._clear_items()
        self.list_title.configure(text="依据条文")
        self.result_title.configure(text="结论")
        _display(self.summary, "")
        self._controls()

    def _pick(self, update):
        if self.busy:
            return
        key = self._selected_key() if update else None
        if update and key is None:
            return
        choice = filedialog.askopenfilename(parent=self.root, title="选择新版手册" if update else "选择手册",
                  filetypes=[("手册文件", "*.txt *.md *.markdown *.docx *.pdf"), ("所有文件", "*.*")])
        if not choice:
            return
        path = Path(choice).expanduser().resolve()
        key = key or os.path.normcase(str(path))

        def progress(done, total):
            if self.closed.is_set():
                raise RuntimeError("窗口已关闭")
            self.events.put(("progress", None, (done, total)))

        def work():
            client, digest = (None, None) if self.reader else local_gguf_client("qwen2.5:7b", "manual_index")
            context = IndexContext() if self.reader else None
            if self.translation_dir is not None:
                from .localized_index import LocalizedIndexContext

                context = LocalizedIndexContext(self.translation_dir)
            record = ingest(self.library, path, key, client, digest, bge_dir=self.bge_dir,
                            progress=progress, index_context=context)
            return record, self._catalog().documents()

        def finish(value):
            record, docs = value
            self._loaded(docs, selected=key)
            self._scope_changed()
            if not record.get("active", True):
                self.status.set("此次导入已保存，搜索使用随后发布的版本。")
            else:
                label = "已复用索引" if record["reused"] else "已完成建库"
                self.status.set(f'{label}　{record["doc_title"]}　共 {record["article_count"]} 段')
        self._start("正在导入 " + path.name + "…", work, finish)

    def _query(self, with_answer):
        if self.busy or not self.documents:
            return
        question, key = self.question.get().strip(), self._selected_key()
        if not question or len(question) > 512:
            self.status.set("请输入 1 至 512 个字符的问题。")
            self.question.focus_set()
            return
        self._scope_changed()

        def work():
            from .__main__ import local_answer_client

            catalog = self._catalog()
            with catalog.read_view():
                if self.reader:
                    client = local_answer_client(self.model, self.reader, self.context) if with_answer else None
                    on_preview = (lambda result: self.events.put(("preview", None, result))) if with_answer else None
                    return self.reader.ask(catalog, client, question, key, preview=on_preview)
                if not with_answer:
                    return question, catalog.search(question, limit=12, doc_key=key)
                return ask(catalog, local_answer_client(self.model), question, key)

        if with_answer:
            self._start("正在检索并核对原文…", work, self._answered)
        else:
            self._start("正在搜索本地原文…", work, self._answered if self.reader else self._searched)

    def _clear_items(self):
        self.items.clear()
        self.evidence.delete(*self.evidence.get_children())
        self.location.configure(text="条文原文")
        _display(self.original, "")

    def _add_item(self, item):
        number, role = ("", "待核对") if self.showing_review else (item["source_id"], item["role_tag"])
        iid = self.evidence.insert("", "end", values=(number, role,
                                   item["doc_title"], item["locator"]))
        self.items[iid] = item

    def _finish_query(self):
        if self.items:
            self.evidence.selection_set(next(iter(self.items)))
            self._show_item()
        self.status.set("查询完成")

    def _searched(self, value):
        question, rows = value
        self.result_title.configure(text="原文检索　" + question, wraplength=max(540, self.root.winfo_width() - 40))
        self.list_title.configure(text="匹配的原文")
        _display(self.summary, f"找到 {len(rows)} 处原文。" if rows else "未找到匹配的原文。")
        for n, row in enumerate(rows, 1):
            self._add_item({**row, "source_id": str(n), "role_tag": "原文匹配", "full_text": row["text"],
                            "snippet": question if question in row["text"] else ""})
        self._finish_query()

    def _answered(self, result):
        self.result_title.configure(text="问题　" + result["query"], wraplength=max(540, self.root.winfo_width() - 40))
        lines = []
        self.group_items = []
        self.parent_blocks = result.get("evidence_blocks", {})
        for group in result["groups"]:
            lines.append(group["scenario_label"] + "　" + "\n".join(group_answer_lines(group)))
            self.group_items.extend(group["items"])
        _display(self.summary, "\n\n".join(lines) or result["notice"])
        seen = {(item["version_id"], item["article_id"]) for item in self.group_items}
        self.review_items = []
        for item in result.get("review_passages", []):
            key = (item["version_id"], item["article_id"])
            if key not in seen:
                self.review_items.append(item)
                seen.add(key)
        self.showing_review = bool(self.parent_blocks and not self.group_items and self.review_items)
        self._answer_table()

    def _toggle_review(self):
        if not self.busy and self.review_items:
            self.showing_review = not self.showing_review
            self._answer_table()

    def _answer_table(self):
        self._clear_items()
        self.list_title.configure(text="其他待核对原文" if self.showing_review else "答案组引文")
        if self.review_items:
            label = ("返回答案组引文" if self.showing_review else f"其他待核对原文（{len(self.review_items)}）")
            self.review_toggle.configure(text=label)
            self.review_toggle.grid()
        else:
            self.review_toggle.grid_remove()
        for item in (self.review_items if self.showing_review else self.group_items):
            if item.get("segments") and not self.showing_review:
                for s in item["segments"]:
                    self._add_item({**item, "source_id": s["key"], "snippet": s["quote"], "selected_segment": s})
            else:
                self._add_item(item)
        self._finish_query()
        self._controls()

    def _show_item(self):
        selection = self.evidence.selection()
        item = self.items.get(selection[0]) if selection else None
        if item:
            self.location.configure(text=f'{item["locator"]}　版本 {item["version_id"][:12]}')
            block = self.parent_blocks.get(item.get("parent_id"))
            if block:
                paragraphs, offset = [], 0
                segment = item.get("selected_segment")
                for paragraph in block["rows"]:
                    body = paragraph["text"]
                    if segment and paragraph["article_id"] == item["article_id"]:
                        segment = {**segment, "start": segment["start"] + offset, "end": segment["end"] + offset}
                    paragraphs.append(body)
                    offset += len(body) + 2
                _display(self.original, "\n\n".join(paragraphs), item["snippet"], segment)
            else:
                _display(self.original, item["full_text"], item["snippet"], item.get("selected_segment"))
        self._controls()

    def _open(self):
        selection = self.evidence.selection()
        if self.busy or not selection:
            return
        item = self.items[selection[0]]
        from .__main__ import _open_original

        def work():
            row = self._catalog().get(item["article_id"])
            if row is None:
                raise ValueError("库中未找到这条依据对应的原件")
            if row["version_id"] != item["version_id"]:
                raise ValueError("保存的原件与所选依据版本不一致")
            if Path(row["original_file"]).suffix.lower() == ".pdf":
                from .pdf_reader import verified_pdf_bytes
                return row, verified_pdf_bytes(row)
            _open_original(row)

        def finish(result):
            if result is not None:
                from .pdf_reader import PdfReader
                row, data = result
                try:
                    reader = PdfReader(self.root, row, data, item.get("snippet", ""), _open_original)
                except Exception as error:
                    self.status.set("PDF 无法打开　" + str(error))
                    return
                self.status.set(f"已打开该版本 PDF 第 {reader.page_number} 页")
            else:
                self.status.set("已打开该版本原件")

        self._start("正在核对并打开原件…", work, finish)

    def close(self):
        self.closed.set()
        self.root.after_cancel(self.poll)
        if not self.busy and self.catalog is not None:
            self.catalog.close()
        self.root.destroy()


def launch(library, bge_dir=None, *, reader=None, model="qwen2.5:7b", context=8192, translation_dir=None):
    root = tk.Tk()
    _Window(root, library, bge_dir, reader=reader, model=model, context=context, translation_dir=translation_dir)
    root.mainloop()
