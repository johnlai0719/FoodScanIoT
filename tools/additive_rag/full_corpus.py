"""Complete local passage index, alongside the curated semantic index."""

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3

ROOT = Path(os.getenv("FOODSCAN_RAG_DATA_DIR") or Path(__file__).resolve().parent).resolve()
CORPUS = ROOT.parent
DATABASE = ROOT / "index" / "full_corpus.sqlite"


def read_rows(path):
    with path.open(encoding="utf-8-sig") as stream:
        for line, text in enumerate(stream, 1):
            if text.strip():
                yield line, json.loads(text)


def pieces(text):
    # Preserve original characters and offsets for citations and regression checks.
    for offset in range(0, len(text), 1200):
        yield offset, text[max(0, offset - 160):offset + 1200]


def records(corpus):
    classes = {(r["source_file"], r["source_line"]): r
               for _, r in read_rows(corpus / "source_classification.jsonl")}
    associations = {r["source_url"]: [a["record_id"] for a in r["additives"]]
                    for _, r in read_rows(corpus / "source_manifest.jsonl")}
    paths = [corpus / name for name in (
        "non_pubchem/source_text.jsonl", "coverage_supplement/source_text.jsonl",
        "official_labeling_sources/source_text.jsonl", "hpa_dri/source_text.jsonl",
        "nova/ca5644en_source_text.jsonl", "tfda_specifications/specification_text_with_ocr.jsonl",
        "agent/demo_safety_sources.jsonl",
    )]
    paths.extend(sorted((corpus / "source_documents").glob("*.jsonl")))
    paths.extend(sorted((corpus / "iarc").glob("source_text.jsonl")))
    for path in paths:
        relative = path.relative_to(corpus).as_posix()
        for line, row in read_rows(path):
            label = classes.get((relative, line), {})
            url = row.get("source_url") or "https://www.fao.org/3/ca5644en/ca5644en.pdf"
            ids = row.get("record_ids") or [a["record_id"] for a in row.get("additives", [])]
            ids = ids or associations.get(url, [])
            parts = row.get("parts")
            publisher = label.get("publisher") or row.get("publisher") or row.get("source") or "unclassified"
            document_type = label.get("document_type") or row.get("document_type") or "needs_review"
            topic = "reference"
            if relative.startswith("official_labeling_sources/"):
                topic = "labeling"
            elif relative.startswith("hpa_dri/"):
                topic = "nutrition"
            elif relative.startswith("nova/"):
                topic = "processing"
            elif relative.startswith("tfda_specifications/"):
                topic, publisher = "specification", "TFDA"
            elif document_type == "scientific_assessment" or relative == "agent/demo_safety_sources.jsonl":
                topic = "safety"
            elif document_type == "regulation":
                topic = "regulation"
            base = {"topic": topic, "publisher": publisher, "source_url": url,
                    "title": row.get("title") or row.get("document_id") or url,
                    "record_ids": ids, "document_type": document_type,
                    "source_file": str(path), "source_line": line,
                    "retrieved_at": row.get("retrieved_at"),
                    "extraction_status": row.get("extraction_status") or row.get("status"),
                    "review_required": document_type == "needs_review" or topic == "reference"}
            if "sections" in row:
                parts = [{"section": s[0], "text": s[1], "annotation_source_url": s[2] if len(s) > 2 else None}
                         for s in row["sections"]]
            if parts is None:
                parts = [{"page": row.get("page", row.get("page_number", row.get("pdf_page"))),
                          "section": row.get("section"), "text": row.get("text", row.get("body_text", ""))}]
            for part_number, part in enumerate(parts):
                yield {**base, **part, "part_number": part_number}
    # The downloaded OpenFoodTox workbook previously had no retrieval path.
    # Preserve sheet/row locators and UUID relationships. Indexing a row does
    # not establish that it applies to a particular scanned additive.
    from openpyxl import load_workbook

    for path in sorted(corpus.rglob("*.xlsx")):
        workbook = load_workbook(path, read_only=True, data_only=False)
        try:
            for sheet in workbook:
                rows = sheet.iter_rows(values_only=True)
                headers = next(rows, ())
                for number, values in enumerate(rows, 2):
                    text = "\n".join(f"{header or f'column_{index + 1}'}: {value}"
                                     for index, (header, value) in enumerate(zip(headers, values))
                                     if value is not None)
                    yield {"topic": "reference", "publisher": "EFSA", "source_url": "https://www.efsa.europa.eu/en/data-report/chemical-hazards-database-openfoodtox",
                           "title": f"OpenFoodTox 3.0 / {sheet.title}", "record_ids": [],
                           "document_type": "reference_table", "source_file": str(path),
                           "source_line": number, "page": None, "section": sheet.title,
                           "part_number": 0, "review_required": True,
                           "extraction_status": "table_row", "text": text}
        finally:
            workbook.close()


def build(corpus=CORPUS, destination=DATABASE):
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".building.sqlite")
    if temporary.exists():
        raise RuntimeError(f"An unfinished build exists: {temporary}")
    coverage = Counter()
    files = Counter()
    indexed_urls = set()
    empty = []
    with closing(sqlite3.connect(temporary)) as connection:
        connection.executescript("""
            CREATE TABLE chunks(id TEXT PRIMARY KEY,topic TEXT,metadata TEXT,text TEXT);
            CREATE VIRTUAL TABLE passages USING fts5(text, tokenize='trigram');
            CREATE TABLE identities(record_id TEXT,chunk_rowid INTEGER);
            CREATE INDEX identities_id ON identities(record_id);
            CREATE INDEX chunks_topic ON chunks(topic);
            CREATE INDEX chunks_source_url ON chunks(json_extract(metadata,'$.source_url'));
            CREATE INDEX chunks_publisher ON chunks(json_extract(metadata,'$.publisher'));
            CREATE TABLE manifest(body TEXT);
        """)
        for row in records(corpus):
            text = row.pop("text", "") or ""
            coverage["source_units"] += 1
            if not text.strip():
                coverage["empty_units"] += 1
                empty.append({k: row.get(k) for k in ("source_file", "source_line", "part_number", "page", "source_url", "extraction_status")})
                continue
            indexed_urls.add(row["source_url"])
            coverage["indexed_units"] += 1
            for offset, passage in pieces(text):
                metadata = {**row, "offset": max(0, offset - 160)}
                key = sha256(json.dumps([metadata, passage], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                cursor = connection.execute("INSERT INTO chunks VALUES(?,?,?,?)",
                                            (key, row["topic"], json.dumps(metadata, ensure_ascii=False), passage))
                connection.execute("INSERT INTO passages(rowid,text) VALUES(?,?)", (cursor.lastrowid, passage))
                connection.executemany("INSERT INTO identities VALUES(?,?)",
                                       [(identifier, cursor.lastrowid) for identifier in row["record_ids"]])
                coverage["chunks"] += 1
                files[row["source_file"]] += 1
        sources = list(read_rows(corpus / "source_manifest.jsonl"))
        missing = [r["source_url"] for _, r in sources if r["source_url"] not in indexed_urls]
        report = {"status": "ready", "counts": dict(coverage), "files": dict(files),
                  "source_manifest_urls": len(sources), "indexed_urls": len(indexed_urls),
                  "unindexed_manifest_urls": missing, "empty_units": empty,
                  "scope": "All extracted passages in the seven source collections, PubChem source documents, and every worksheet/row in local OpenFoodTox XLSX. Original downloads with no extracted text remain listed as gaps."}
        connection.execute("INSERT INTO manifest VALUES(?)", (json.dumps(report, ensure_ascii=False),))
        connection.commit()
        connection.execute("PRAGMA optimize")
    temporary.replace(destination)
    destination.with_suffix(".coverage.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


class FullCorpus:
    def __init__(self, path=DATABASE):
        self.path = path
        with self.connect() as connection:
            self.manifest = json.loads(connection.execute("SELECT body FROM manifest").fetchone()[0])

    def connect(self):
        return closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True))

    def catalog(self):
        with self.connect() as connection:
            rows = connection.execute("""SELECT json_extract(metadata,'$.source_url'),
                group_concat(DISTINCT topic), group_concat(DISTINCT json_extract(metadata,'$.publisher')),
                group_concat(DISTINCT json_extract(metadata,'$.document_type')),count(*),
                group_concat(DISTINCT json_extract(metadata,'$.source_file'))
                FROM chunks GROUP BY json_extract(metadata,'$.source_url') ORDER BY 1""").fetchall()
        return [{"source_url": row[0], "topics": row[1].split(","), "publishers": row[2].split(","),
                 "document_types": row[3].split(","), "chunks": row[4], "source_files": row[5].split(",")}
                for row in rows]

    def search(self, question, topic=None, record_id=None, limit=4, publishers=None, source_url=None, source_prefix=None,
               assessment_focus=False):
        terms = re.findall(r"\b\d{2,7}-\d{2}-\d\b|[a-zA-Z0-9][a-zA-Z0-9-]{2,}|[\u3400-\u9fff]{2,}", question)
        terms = [term for term in terms if term.casefold() not in {"the", "and", "what", "是什麼", "安全嗎"}]
        # Chinese questions have no spaces. Trigrams allow them to match documents
        # whose wording includes punctuation or a different interrogative suffix.
        tokens = []
        for term in terms:
            if re.search(r"[\u3400-\u9fff]", term):
                size = min(3, len(term))
                tokens.extend(term[i:i + size] for i in range(len(term) - size + 1))
            else:
                tokens.append(term)
        tokens = list(dict.fromkeys(tokens))[:40]
        clauses, params = [], []
        if topic:
            clauses.append("c.topic=?")
            params.append(topic)
        if record_id:
            clauses.append("c.rowid IN (SELECT chunk_rowid FROM identities WHERE record_id=?)")
            params.append(record_id)
        if publishers:
            placeholders = ",".join("?" for _ in publishers)
            clauses.append(f"json_extract(c.metadata,'$.publisher') IN ({placeholders})")
            params.extend(sorted(publishers))
        if source_url:
            clauses.append("json_extract(c.metadata,'$.source_url')=?")
            params.append(source_url)
        if source_prefix:
            clauses.append("json_extract(c.metadata,'$.source_url') LIKE ?")
            params.append(source_prefix + "%")
        if assessment_focus:
            clauses.append("""(json_extract(c.metadata,'$.source_url') LIKE '%/jecfa/jeceval/%'
                OR json_extract(c.metadata,'$.source_file') LIKE '%demo_safety_sources.jsonl'
                OR json_extract(c.metadata,'$.publisher')='IARC'
                OR lower(json_extract(c.metadata,'$.section'))='abstract')""")
        where = " AND ".join(clauses) or "1"
        with self.connect() as connection:
            connection.row_factory = sqlite3.Row
            indexed_tokens = [token for token in tokens if len(token) >= 3]
            if assessment_focus:
                # Summary documents are already substance-bound. Their first
                # passage carries the evaluation header or abstract, even when
                # it does not repeat the substance's name in the body.
                rows = connection.execute(
                    f"SELECT c.*,0 relevance FROM chunks c WHERE {where} AND json_extract(c.metadata,'$.offset')=0 ORDER BY c.rowid LIMIT ?",
                    [*params, limit],
                ).fetchall()
            elif indexed_tokens:
                expression = " OR ".join('"' + token.replace('"', '""') + '"' for token in indexed_tokens)
                query = f"SELECT c.*, -bm25(passages) relevance FROM passages JOIN chunks c ON c.rowid=passages.rowid WHERE passages MATCH ? AND {where} ORDER BY bm25(passages),c.rowid LIMIT ?"
                rows = connection.execute(query, [expression, *params, limit]).fetchall()
            elif tokens:
                relevance = " + ".join("(instr(lower(c.text), lower(?))>0)" for _ in tokens)
                query = f"SELECT c.*,({relevance}) relevance FROM chunks c WHERE {where} ORDER BY relevance DESC,c.rowid LIMIT ?"
                rows = connection.execute(query, [*tokens, *params, limit]).fetchall()
            else:
                rows = connection.execute(f"SELECT c.*,0 relevance FROM chunks c WHERE {where} ORDER BY c.rowid LIMIT ?", [*params, limit]).fetchall()
            if not rows and (record_id or source_url):
                rows = connection.execute(f"SELECT c.*,0 relevance FROM chunks c WHERE {where} ORDER BY c.rowid LIMIT ?", [*params, limit]).fetchall()
            return [{**json.loads(row["metadata"]), "id": row["id"], "text": row["text"],
                     "retrieval": "full_local_corpus", "retrieval_score": row["relevance"]}
                    for row in rows if row["relevance"] or record_id or source_url]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--query")
    parser.add_argument("--topic")
    parser.add_argument("--record-id")
    args = parser.parse_args()
    if args.query:
        print(json.dumps(FullCorpus().search(args.query, args.topic, args.record_id), ensure_ascii=False, indent=2))
    else:
        report = build()
        print(json.dumps({k: v for k, v in report.items() if k not in {"files", "empty_units", "unindexed_manifest_urls"}}, ensure_ascii=False))
