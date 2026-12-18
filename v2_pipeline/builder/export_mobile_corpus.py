"""Export a verified frozen PC snapshot as a portable LS package."""
from contextlib import closing
from functools import lru_cache
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile
import argparse
import json
import shutil
import sqlite3
import subprocess
import sys
import unicodedata

import numpy as np
import pymupdf

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
REVISION = "a583e91972be252539371283e4e680e7a543644d"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def norm(text):
    return "".join(unicodedata.normalize("NFKC",text).split())


def add_parents(connection, index, doc, rowids, rows, pdf):
    connection.executescript((CONTRACTS/"mobile_parent_layout.sql").read_text("utf8"))
    index.load(doc["doc_key"])
    blocks={block.id:block for block in index.parents.values()}
    virtual={key:row for key,row in rows.items() if key not in index.parents}
    connection.executemany("INSERT INTO ls_parent_blocks VALUES(?,?,?,?,?,?)",[
        (block.id,doc["doc_key"],doc["version_id"], block.section[1],block.title,int(block.whole))
        for block in blocks.values()
    ])
    connection.executemany("INSERT INTO ls_parent_blocks VALUES(?,?,?,?,?,?)",[
        (key,doc["doc_key"],doc["version_id"],row["chapter"],row["chapter"] or row["locator"],0)
        for key,row in virtual.items()
    ])
    members=[]
    for block in blocks.values():
        for i,row in enumerate(block.rows):
            key=row["article_id"]
            table=row.get("table")
            header=index.headers.get((row["doc_key"],table["id"])) if table and row["kind"]=="table_row" else None
            members.append((rowids[key],block.id,i,row.get("kind") or "passage",rowids[header["article_id"]] if header else None))
    for key in rowids:
        if key in index.parents:
            continue
        if key not in virtual:
            inferred=connection.execute("SELECT chapter FROM clauses WHERE rowid=?",(rowids[key],)).fetchone()[0]
            connection.execute("INSERT INTO ls_parent_blocks VALUES(?,?,?,?,?,0)",
                               (key, doc["doc_key"], doc["version_id"], inferred, inferred))
        kind=connection.execute("SELECT kind FROM passages WHERE rowid=?",(rowids[key],)).fetchone()[0]
        members.append((rowids[key],key,0,kind or "contents",None))
    connection.executemany("INSERT INTO ls_parent_members VALUES(?,?,?,?,?)",members)

    @lru_cache(maxsize=12)
    def searchable(page):
        return norm(pdf[page-1].get_text())

    def spans(row):
        pages = row["pages"]
        text = row["text"]
        if not pages:
            return
        if len(pages)==1:
            yield pages[0],0,len(text.encode("utf-16-le"))//2
            return
        offset=0
        for line in text.splitlines(keepends=True):
            visible=norm(line)
            end=offset+len(line.encode("utf-16-le"))//2
            if len(visible)>=8:
                matched=[page for page in pages if visible in searchable(page)]
                if len(matched)==1:
                    yield matched[0],offset,end
            offset=end

    connection.executemany("INSERT INTO ls_pdf_spans VALUES(?,?,?,?)",(
        (rowids[key],page,a,b) for key,row in rows.items() for page,a,b in spans(row)
    ))
    edges=set()
    for key,row in rows.items():
        for _,_,target in index.cited_numbered(row,row["text"]):
            edges.update((key,link["article_id"]) for link in target
                         if link["article_id"] in rowids and link["article_id"]!=key)
    connection.executemany(
        "INSERT OR IGNORE INTO clause_links(from_id,to_id,link_type) VALUES(?,?,'reference')", sorted(edges)
    )


def check_assets(database, vectors, manifest, pdf):
    with closing(sqlite3.connect(database)) as conn:
        meta=dict(conn.execute("SELECT key,value FROM corpus_meta"))
        require(conn.execute("PRAGMA quick_check").fetchone()==("ok",), "invalid SQLite corpus")
        require(meta["schema_version"]==manifest["corpus_schema"] and meta["vector_dim"]=="512","base schema mismatch")
        count=int(meta["article_count"])
        require(count>0 and vectors.stat().st_size==count*2048 and digest(vectors)==meta["vectors_f32_sha256"],
                "vectors not aligned with metadata")
        require(conn.execute("SELECT count(*),min(rowid),max(rowid) FROM clauses").fetchone()==(count,1,count),
                "noncontiguous rowids")
        require(conn.execute("SELECT count(*) FROM clauses_fts").fetchone()[0]==count, "extra FTS rows")
        doc=manifest["documents"][0]
        for row, article, doc_id, version, page, all_pages, text, checksum, search_id in conn.execute(
            "SELECT c.rowid,c.article_id,c.doc_id,c.version_id,c.pdf_page_start,c.pdf_pages_all_json,c.text,c.sha256,"
            "f.article_id FROM clauses c LEFT JOIN clauses_fts f ON c.rowid=f.rowid"
        ):
            require(doc_id==doc["doc_id"] and version==doc["version_id"] and text and article==search_id
                    and sha256(text.encode()).hexdigest()==checksum, f"row {row} source mapping mismatch")
            pages=json.loads(all_pages)
            require(pages and pages==sorted(set(pages)) and pages[0]==page and
                    1<=page<=pages[-1]<=len(pdf),f"row {row} physical pages mismatch")
        tokens=list(conn.execute("SELECT rowid,tokens FROM clauses_fts"))
        for token in ("第16条","3.5","3.5.2"):
            expected=sorted(rowid for rowid, joined in tokens if token in joined.split())
            found=[rowid for rowid, in conn.execute(
                "SELECT rowid FROM clauses_fts WHERE clauses_fts MATCH ? ORDER BY rowid", (f'"{token}"',)
            )]
            require(found==expected,f"SQLite FTS5 token mismatch for {token}")
        if manifest["parent_schema"]=="ls-parents-1":
            require(not conn.execute("PRAGMA foreign_key_check").fetchall(),"dangling parent or row reference")
            require(conn.execute("SELECT count(*) FROM ls_parent_members").fetchone()[0]==count,
                    "a search row needs a parent")
            require(not conn.execute("SELECT parent_id FROM ls_parent_members GROUP BY parent_id "
                                     "HAVING min(ordinal)<>0 OR count(*)<>max(ordinal)+1").fetchone(),
                    "noncontiguous parent order")
    data=np.memmap(vectors,dtype="<f4",mode="r",shape=(count,512))
    for batch in np.array_split(data, max(1,(count+2047)//2048)):
        require(np.all(np.isfinite(batch)) and np.allclose(np.linalg.norm(batch,axis=1),1,atol=.001,rtol=0),
                "unscaled sidecar vector")
    return count


def export(pc_root, library, doc_key, output, legacy):
    head=subprocess.check_output(["git","rev-parse","HEAD"],cwd=pc_root,text=True).strip()
    require(head==REVISION,"PC data must use the frozen a583e91 worktree")
    changed=subprocess.run(["git","diff","--quiet","HEAD","--","contracts",
                            "v2_pipeline/manual_library","v2_pipeline/builder"],cwd=pc_root)
    require(changed.returncode==0,"frozen PC indexing code has local modifications")
    # Use the frozen PC parser and parent grouping even when launched from the mobile branch.
    sys.path.insert(0,str(pc_root.resolve()))
    from v2_pipeline.manual_library.catalog import Catalog
    from v2_pipeline.manual_library.parent_blocks import ParentIndex

    require(not output.exists(), "package already exists")
    output.parent.mkdir(parents=True,exist_ok=True)
    with (closing(Catalog(library)) as catalog, catalog.read_view(),
          TemporaryDirectory(dir=output.parent) as scratch):
        doc,= [record for record in catalog.documents() if record["doc_key"]==doc_key]
        original=Path(doc["original_file"])
        require(original.suffix.lower()==".pdf" and digest(original)==doc["source_sha256"], "source PDF damaged")
        vectors=original.parent/"vectors.f32"
        database=Path(scratch)/"ls_corpus.db"
        copy_from=original.parent/"ls_corpus.db"
        shutil.copy2(copy_from,database)
        with pymupdf.open(original) as pdf, closing(sqlite3.connect(database)) as conn, conn:
            conn.execute("DELETE FROM corpus_meta WHERE key='source_path'")
            rowids=dict(conn.execute("SELECT article_id,rowid FROM clauses"))
            if not legacy:
                rows={row["article_id"]:row for row in catalog.ordered_sources(doc["doc_key"])}
                add_parents(conn,ParentIndex(catalog),doc,rowids,rows,pdf)
            pages=len(pdf)
        original_path="originals/"+doc["source_sha256"]+".pdf"
        paths={"ls_corpus.db":database,"vectors.f32":vectors,original_path:original}
        manifest={"format":"ls-package-1","corpus_schema":"ls-v2-1",
                  "parent_schema":"single-row" if legacy else "ls-parents-1","source_revision":REVISION,
                  "documents":[dict(doc_id=doc_key,version_id=doc["version_id"],title=doc["doc_title"],
                                    original_path=original_path,pdf_page_count=pages)],
                  "files":[dict(path=k,bytes=v.stat().st_size,sha256=digest(v)) for k,v in paths.items()]}
        with pymupdf.open(original) as pdf:
            total=check_assets(database,vectors,manifest,pdf)
        staged=Path(scratch)/"bundle.part"
        with ZipFile(staged,"x",allowZip64=True) as archive:
            archive.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",ZIP_DEFLATED)
            for name,path in paths.items():
                archive.write(path,name,ZIP_STORED if name==original_path else ZIP_DEFLATED)
        with ZipFile(staged) as archive:
            require(set(archive.namelist())=={"manifest.json",*paths},"package members mismatch")
            for item in manifest["files"]:
                require(archive.getinfo(item["path"]).file_size==item["bytes"],"zip member length mismatch")
                with archive.open(item["path"]) as read:
                    require(file_digest(read,"sha256").hexdigest()==item["sha256"],"zip member hash mismatch")
        staged.rename(output)
        print(json.dumps(dict(file=output.name,sha256=digest(output), pages=pages, rows=total,
                              input_snapshot=doc["snapshot_id"], source_sha256=doc["source_sha256"],
                              desktop_db_sha256=digest(copy_from)),ensure_ascii=False),flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--pc-root",type=Path,required=True,help="worktree at frozen PC revision a583e91")
    parser.add_argument("library",type=Path)
    parser.add_argument("doc_key")
    parser.add_argument("out",type=Path)
    parser.add_argument("--single-row",action="store_true")
    args=parser.parse_args()
    export(args.pc_root,args.library,args.doc_key,args.out,args.single_row)
