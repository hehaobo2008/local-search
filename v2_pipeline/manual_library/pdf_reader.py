"""Display the exact verified PDF bytes at the physical page of a citation."""

import hashlib
import math
import tkinter as tk
from pathlib import Path
from tkinter import ttk


def verified_pdf_bytes(row):
    data = Path(row["original_file"]).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != row["source_sha256"] or digest != row["version_id"]:
        raise ValueError("保存的 PDF 与引用版本指纹不一致")
    return data


def _citation_page(doc, row, quote):
    pages = list(dict.fromkeys([row["page"], *(row.get("pages") or [])]))
    if any(not isinstance(n, int) or not 1 <= n <= len(doc) for n in pages):
        raise ValueError("引用页码超出该版本 PDF 的范围")
    query = "".join(quote.split())
    if len(pages) > 1 and query:
        texts = ["".join(doc[n - 1].get_text(sort=True).split()) for n in pages]
        for n, text in zip(pages, texts):
            if query in text:
                return n
        # If the quotation spans a physical break, open where its text starts.
        # Headers/footers can interrupt a verbatim cross-page match.
        for n, text in zip(pages, texts):
            if len(query) >= 12 and query[:12] in text:
                return n
    return pages[0]


def _quote_bounds(page, quote, *, prefix='', whole_line=False):
    import pymupdf

    query = "".join(quote.strip().strip("|").split())
    if not query:
        return ()
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    text, location = [], []
    for block_no, block in enumerate(page.get_text("rawdict", flags=flags)["blocks"]):
        for line_no, line in enumerate(block.get("lines", [])):
            for span in line["spans"]:
                for char in span["chars"]:
                    if not char["c"].isspace():
                        text.append(char["c"])
                        location.append(((block_no, line_no), char["bbox"]))
    text = "".join(text)
    leading = "".join(prefix.split())
    needle = leading + query
    match, start = None, text.find(needle)
    while start >= 0:
        end = start + len(needle)
        if (not whole_line or location[start][0] == location[end - 1][0] and
                (start == 0 or location[start - 1][0] != location[start][0]) and
                (end == len(text) or location[end - 1][0] != location[end][0])):
            if match is not None:
                return ()
            match = start
        start = text.find(needle, start + 1)
    if match is None:
        return ()
    bounds = {}
    for line, box in location[match + len(leading):match + len(needle)]:
        rect = pymupdf.Rect(box)
        bounds[line] = bounds[line] | rect if line in bounds else rect
    return tuple(bounds.values())


def _citation_highlights(doc, row, quote):
    """Locate an exact citation, including an unambiguous continuation across pages."""
    first = _citation_page(doc, row, quote)
    if (rects := (row.get("table") or {}).get("rects")) and quote == row["text"]:
        import pymupdf

        bounds = tuple(pymupdf.Rect(box) for box in rects)
        if all(not box.is_empty and doc[first - 1].rect.contains(box) for box in bounds):
            return first, {first: bounds}
    if bounds := _quote_bounds(doc[first - 1], quote):
        return first, {first: bounds}
    pages = list(dict.fromkeys([row["page"], *(row.get("pages") or [])]))
    parts = [line for line in quote.splitlines() if line.strip()]
    if len(parts) < 2:
        return first, {}
    before, match, after = row["text"].partition(quote)
    if not match or quote in after:
        return first, {}

    # A quote can start with the last few characters of a printed line.
    # Use that same line's preceding text to locate the characters unambiguously.
    leading = before.rsplit("\n", 1)[-1].strip()
    trailing = after.split("\n", 1)[0].strip()
    highlights = {}
    for i, part in enumerate(parts):
        matches = {n: boxes for n in pages if leading and (boxes := _quote_bounds(doc[n - 1], part, prefix=leading))}
        if not matches:
            matches = {n: boxes for n in pages
                       if (boxes := _quote_bounds(doc[n - 1], part)
                           or _quote_bounds(doc[n - 1], part, whole_line=True))}
        if len(matches) > 1 and not leading and (i < len(parts) - 1 or not trailing):
            # A whole source line is stronger evidence than its substring in another paragraph.
            matches = {n: boxes for n in matches if (boxes := _quote_bounds(doc[n - 1], part, whole_line=True))}
        if len(matches) != 1:
            return first, {}
        n, boxes = next(iter(matches.items()))
        if highlights:
            previous = next(reversed(highlights))
            if not 0 <= n - previous <= 1:
                return first, {}
            if n == previous and boxes[0].y0 < highlights[n][-1].y0:
                return first, {}
        highlights.setdefault(n, []).extend(boxes)
        leading = ""
    return next(iter(highlights)), {n: tuple(boxes) for n, boxes in highlights.items()}


class PdfReader:
    def __init__(self, parent, row, data, quote, open_system):
        import pymupdf

        self.doc = pymupdf.open(stream=data, filetype="pdf")
        try:
            if self.doc.needs_pass:
                raise ValueError("该 PDF 需要密码")
            self.page_number, self.citation_highlights = _citation_highlights(self.doc, row, quote)
            for number, bounds in self.citation_highlights.items():
                page = self.doc[number - 1]
                page.add_highlight_annot(bounds)
        except Exception:
            self.doc.close()
            raise
        self.window = tk.Toplevel(parent)
        self.window.transient(parent)
        self.window.title(row["doc_title"] + " · 引用原件")
        self.window.geometry("900x700")
        self.window.minsize(540, 320)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(1, weight=1)
        self.window.bind("<Destroy>", self._destroyed)
        bar = ttk.Frame(self.window, padding=(8, 6))
        bar.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Button(bar, text="返回", command=self.window.destroy).pack(side="left")
        self.previous = ttk.Button(bar, text="上一页", command=lambda: self.show_page(self.page_number - 1))
        self.previous.pack(side="left", padx=(10, 0))
        self.label = ttk.Label(bar, anchor="center")
        self.label.pack(side="left", padx=6)
        self.following = ttk.Button(bar, text="下一页", command=lambda: self.show_page(self.page_number + 1))
        self.following.pack(side="left")
        ttk.Button(bar, text="缩小", command=lambda: self.zoom(.8)).pack(side="left", padx=(10, 0))
        ttk.Button(bar, text="放大", command=lambda: self.zoom(1.25)).pack(side="left")
        self.status = tk.StringVar(self.window)

        def launch_system():
            try:
                open_system(row)  # Recheck the on-disk file before launching another reader.
            except (ValueError, OSError) as exc:
                self.status.set(str(exc))

        ttk.Button(bar, text="用系统阅读器打开", command=launch_system).pack(side="right")
        self.canvas = tk.Canvas(self.window, highlightthickness=0, background="#545b64")
        self.canvas.grid(row=1, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(self.window, orient="vertical", command=self.canvas.yview)
        vertical.grid(row=1, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(self.window, orient="horizontal", command=self.canvas.xview)
        horizontal.grid(row=2, column=0, sticky="ew")
        self.canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        ttk.Label(self.window, textvariable=self.status, padding=(8, 4)).grid(row=3, column=0, sticky="w")
        self.status.set(f'{row["locator"]}　版本 {row["version_id"][:12]}')
        self.image = self.canvas.create_image(0, 0, anchor="nw")
        self.photo = None
        self.scale = min(1.5, 850 / max(1, self.doc[self.page_number - 1].rect.width))
        self.window.bind("<Escape>", lambda _: self.window.destroy())
        self.window.bind("<Prior>", lambda _: self.show_page(self.page_number - 1))
        self.window.bind("<Next>", lambda _: self.show_page(self.page_number + 1))
        self.canvas.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(-int(e.delta / 120), "units"))
        self.canvas.bind("<Button-4>", lambda _: self.canvas.yview_scroll(-1, "units"))
        self.canvas.bind("<Button-5>", lambda _: self.canvas.yview_scroll(1, "units"))
        try:
            self.show_page(self.page_number)
        except Exception:
            self.window.destroy()
            raise

    def show_page(self, number):
        import pymupdf

        if not 1 <= number <= len(self.doc):
            return
        page = self.doc[number - 1]
        width, height = max(1, page.rect.width), max(1, page.rect.height)
        scale = min(self.scale, 8192 / max(width, height), math.sqrt(6_000_000 / (width * height)))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
        photo = tk.PhotoImage(master=self.canvas, data=pix.tobytes("ppm"), format="PPM")
        self.canvas.itemconfigure(self.image, image=photo)
        self.canvas.configure(scrollregion=(0, 0, pix.width, pix.height))
        if number != self.page_number:
            self.canvas.yview_moveto(0)
            self.canvas.xview_moveto(0)
        if (self.photo is None or number != self.page_number) and (bounds := self.citation_highlights.get(number)):
            self.canvas.yview_moveto(max(0, (bounds[0].y0 * scale - 64) / pix.height))
        self.photo = photo
        self.page_number = number
        self.label.configure(text=f"第 {number} / {len(self.doc)} 页　{scale:.0%}")
        self.previous.configure(state="normal" if number > 1 else "disabled")
        self.following.configure(state="normal" if number < len(self.doc) else "disabled")

    def zoom(self, factor):
        self.scale = max(.1, min(4., self.scale * factor))
        self.show_page(self.page_number)

    def _destroyed(self, event):
        if event.widget is self.window:
            self.doc.close()
            self.photo = None
