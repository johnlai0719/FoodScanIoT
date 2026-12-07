import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET

import numpy as np
import requests
from bs4 import BeautifulSoup

from embedding import MODEL, ROOT, load_embedding

CORPUS = ROOT.parent
INDEX = ROOT / "index"

def rows(name):
    with (CORPUS / name).open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)

def piece(text, size=1000, overlap=160):
    text = re.sub(r"\s+", " ", text).strip()
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = text.rfind(" ", start + size - 150, end)
            if boundary != -1:
                end = boundary
        yield text[start:end]
        if end == len(text):
            break
        start = end - overlap

def documents():
    classification = {
        (row["source_file"], row["source_line"]): row
        for row in rows("source_classification.jsonl")
        if row["document_type"] == "scientific_assessment"
    }
    for name in ("non_pubchem/source_text.jsonl", "coverage_supplement/source_text.jsonl"):
        for line, row in enumerate(rows(name), 1):
            label = classification.get((name, line))
            if not label:
                continue
            source = row["source_url"]
            if source != label["source_url"]:
                raise ValueError(f"Source classification stale for {name}:{line}")
            if row.get("relevance", "").startswith("Context only:"):
                continue
            ids = sorted({a["record_id"] for a in row["additives"]})
            for part in row["parts"]:
                yield "safety", label["publisher"], source, row.get("title") or source, part.get("page"), part.get("section"), ids, part["text"]
    for row in rows("agent/demo_safety_sources.jsonl"):
        yield "safety", row["publisher"], row["source_url"], row["title"], None, row["section"], row["record_ids"], row["text"]
    for row in rows("official_labeling_sources/source_text.jsonl"):
        yield "labeling", "TFDA", row["source_url"], row["document_id"], row["page"], row["topic"], [], row["text"]
    for row in rows("hpa_dri/source_text.jsonl"):
        if row["extraction_status"] == "ok" and row["page_number"] > 12:
            yield "nutrition", "HPA", row["source_url"], row["title"], row["page_number"], None, [], row["body_text"]
    for row in rows("nova/ca5644en_source_text.jsonl"):
        if row["topic"] == "nova_classification":
            yield "processing", "FAO", "https://www.fao.org/3/ca5644en/ca5644en.pdf", row["title"], row["pdf_page"], f"Printed page {row['printed_page']}", [], row["text"]

def atomic(path, data):
    temp = path.with_name(path.name + ".tmp")
    temp.write_bytes(data)
    temp.replace(path)

def collect_demo_sources():
    target = ROOT / "demo_safety_sources.jsonl"
    if target.exists():
        return
    results = []
    for code, record_id, expected_cas in [("2443", "ADD-0001", "110-44-1"), ("2724", "ADD-0002", "24634-61-5")]:
        url = f"https://apps.who.int/food-additives-contaminants-jecfa-database/Home/Chemical/{code}"
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, "html.parser")
        content = soup.select_one("main") or soup.body
        text = " ".join(content.stripped_strings)
        heading = soup.find("h1")
        if not heading or expected_cas not in text or "expressed as sorbic acid" not in text.lower():
            raise ValueError(f"Could not verify identity and scope for {url}")
        start = text.find("Evaluation year:")
        end = text.find("Previous Years:", start)
        results.append({"publisher": "JECFA", "source_url": url, "record_ids": [record_id],
                        "title": heading.get_text(" ", strip=True), "section": "Evaluations",
                        "text": text[start:end if end > start else start + 1700]})
    url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
    response = requests.get(url, params={"db": "pubmed", "id": "32626251", "retmode": "xml"}, timeout=30)
    response.raise_for_status()
    article = ET.fromstring(response.content)
    doi = "10.2903/j.efsa.2019.5625"
    if not any(x.text == doi for x in article.findall(".//ArticleId")):
        raise ValueError("EFSA article DOI mismatch")
    abstract = " ".join("".join(x.itertext()) for x in article.findall(".//AbstractText"))
    if not abstract or "sorbic acid" not in abstract.lower():
        raise ValueError("EFSA abstract unavailable")
    results.append({"publisher": "EFSA", "source_url": f"https://doi.org/{doi}", "record_ids": ["ADD-0001", "ADD-0002"],
                    "title": "2019 follow-up assessment of sorbic acid and potassium sorbate",
                    "section": "Abstract", "text": abstract})
    atomic(target, "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in results).encode())

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", action="store_true")
    args = parser.parse_args()
    collect_demo_sources()
    entries = []
    seen = set()
    for topic, publisher, url, title, page, section, ids, text in documents():
        for unit in piece(text):
            key = sha256(json.dumps([topic, url, page, section, ids, unit], ensure_ascii=False).encode()).hexdigest()
            if key in seen:
                continue
            seen.add(key)
            entries.append({"id": key, "topic": topic, "publisher": publisher, "source_url": url,
                            "title": title, "page": page, "section": section, "record_ids": ids, "text": unit})
    safety_documents = defaultdict(list)
    other = []
    for row in entries:
        if row["topic"] == "safety":
            safety_documents[row["source_url"]].append(row)
        else:
            other.append(row)
    indicators = re.compile(r"acceptable daily intake|group adi|no adi|\badi\b|conclusions?|evaluation|no safety concern|not specified", re.I)
    entries = other
    for group in safety_documents.values():
        ranked = sorted(group, key=lambda row: len(indicators.findall(row["text"])), reverse=True)
        entries.extend(ranked[:12])
    print(dict(Counter(row["topic"] for row in entries)), flush=True)
    if args.count:
        return
    INDEX.mkdir(exist_ok=True)
    model = load_embedding(offline=False)
    vectors = []
    for start in range(0, len(entries), 128):
        batch = entries[start:start + 128]
        vectors.extend(model.embed([f'passage: {row["title"]} {row["text"]}' for row in batch], batch_size=16))
        if start % 1024 == 0 or start + len(batch) == len(entries):
            print(f"{start + len(batch)}/{len(entries)}", flush=True)
    matrix = np.asarray(vectors, dtype=np.float32)
    if matrix.shape != (len(entries), 384) or not np.isfinite(matrix).all():
        raise ValueError("Invalid embedding matrix")
    raw = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in entries).encode()
    version = sha256(raw).hexdigest()[:16]
    buffer = BytesIO()
    np.save(buffer, matrix, allow_pickle=False)
    atomic(INDEX / f"{version}.npy", buffer.getvalue())
    atomic(INDEX / f"{version}.jsonl", raw)
    atomic(INDEX / "manifest.json", json.dumps({"model": MODEL, "rows": len(entries),
        "version": version, "counts": dict(Counter(row["topic"] for row in entries))}, indent=2).encode())

if __name__ == "__main__":
    main()
