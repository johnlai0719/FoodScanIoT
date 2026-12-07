from collections import defaultdict
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Literal
import unicodedata

from fastapi import FastAPI, HTTPException
import numpy as np
from pydantic import BaseModel, Field

from embedding import MODEL, ROOT, load_embedding
from full_corpus import FullCorpus

Topic = Literal["additive_info", "regulation", "specification", "safety", "labeling", "nutrition", "processing", "reference"]
DATABASE = "product_db"
CONTAINER = os.getenv("FOODSCAN_RAG_DB_CONTAINER", "Competition-db-1")
LABEL_SOURCE = "https://data.gov.tw/dataset/9640"
NOVA_SOURCE = "https://www.fao.org/family-farming/detail/en/c/1735103/"
LABEL_REFERENCE_URL = "https://www.fda.gov.tw/tc/includes/GetFile.ashx?id=f639057139719594572&type=2"
LABEL_DAILY_REFERENCE = {
    "energy_kcal": 2000, "protein_g": 60, "fat_g": 60, "saturated_fat_g": 18,
    "carbohydrate_g": 300, "sodium_mg": 2000, "fiber_g": 25,
}
ROUTING = {
    "additive_info": r"做什麼|用途|有哪些添加物|有什麼添加物|有哪些食品添加物|什麼是",
    "regulation": r"法規|合法|准用|允許|限量|禁用|可用在|可以用在|可用於|可以用於|使用範圍|可不可以用",
    "specification": r"純度|規格|鑑別|化學式|分子量",
    "safety": r"安全|風險|毒性|致癌|有害|擔心|超量|\badi\b|jecfa|efsa|codex|gsfa|iarc|國際癌症研究",
    "labeling": r"標示|標籤|警語|過敏|無糖|低糖|低鈉|高蛋白",
    "nutrition": r"健康|營養|攝取|熱量|蛋白質|控鈉|飽和脂肪|每日|參考值|鈉|nutri.score",
    "processing": r"超加工|加工程度|\bnova\b",
    "reference": r"pubchem|pubmed|openfoodtox|\bcas\b|化學資料|文獻|研究原文|化學品資料",
}
DIRECT_TOPICS = {"additive_info", "regulation", "specification"}
ADDITIVE_TOPICS = DIRECT_TOPICS | {"safety"}
PACKAGE_ADDITIVE_LIMIT = 8

class ScanIngredient(BaseModel):
    name: str = Field(max_length=300)
    isAdditive: bool | str = False
    officialName: str | None = Field(default=None, max_length=300)
    record_id: str | None = Field(default=None, pattern=r"^ADD-\d{4}$")
    inDatabase: bool | None = None

class ScanProduct(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    barcode: str | None = Field(default=None, max_length=40)

class PackageContext(BaseModel):
    product_info: ScanProduct | None = None
    barcode: str | None = Field(default=None, max_length=40)
    ingredients_detail: list[ScanIngredient] = Field(max_length=250)

class Query(BaseModel):
    question: str = Field(min_length=1, max_length=1500, description="Natural-language question; use original user wording.")
    record_id: str | None = Field(default=None, pattern=r"^ADD-\d{4}$", description="Use the scan's additive record ID when known.")
    additive: str | None = Field(default=None, max_length=160, description="Exact name, alias, INS or E number when the scan ID is absent.")
    topics: list[Topic] | None = Field(default=None, max_length=8, description="Explicit evidence routes. Auto-detected if omitted.")
    package: PackageContext | None = Field(default=None, description="Current scan result with product_info and ingredients_detail. Restricts additive evidence to this package.")
    nutri_score: Literal["A", "B", "C", "D", "E"] | None = Field(default=None, description="Grade already calculated by FoodScanIoT for the scanned product.")
    limit: int = Field(default=4, ge=1, le=8, description="Maximum evidence passages per topic.")
    publishers: list[Literal["JECFA", "EFSA", "IARC", "CODEX", "GSFA"]] | None = Field(default=None, max_length=5)
    assessment_focus: bool = Field(default=False, description="Prioritize attributable assessment summaries for general consumer safety questions.")


class CorpusQuery(Query):
    publisher: str | None = Field(default=None, max_length=80)
    source_url: str | None = Field(default=None, max_length=2048,
                                  description="Exact URL already present in the local source catalog. Does not fetch the internet.")

def db(sql):
    command = ["docker", "exec", "-e", "PGCLIENTENCODING=UTF8", "-i", CONTAINER, "sh", "-lc",
               'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d product_db -Atq']
    result = subprocess.run(command, input=("BEGIN READ ONLY;\n" + sql + "\nCOMMIT;\n").encode(),
                            capture_output=True, check=True, timeout=12)
    return [json.loads(line) for line in result.stdout.decode("utf-8").splitlines() if line.strip()]

def normalize(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or "")).casefold())

def code_value(value):
    value = normalize(value)
    match = re.fullmatch(r"(?:ins|e)?(\d{3,4}[a-z]?(?:\([ivx]+\))?)", value)
    return match[1] if match else None

def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)

class Search:
    def __init__(self):
        index = ROOT / "index"
        manifest = json.loads((index / "manifest.json").read_text(encoding="utf-8"))
        if manifest["model"] != MODEL:
            raise ValueError("Index embedding model mismatch")
        stem = manifest["version"]
        with (index / f"{stem}.jsonl").open(encoding="utf-8") as file:
            self.entries = list(map(json.loads, file))
        self.vectors = np.load(index / f"{stem}.npy", mmap_mode="r", allow_pickle=False)
        if self.vectors.shape != (len(self.entries), 384) or len(self.entries) != manifest["rows"]:
            raise ValueError("Index metadata and vectors differ")
        self.counts = manifest["counts"]
        self.model = load_embedding()
        additives = db("""SELECT json_build_object('record_id',record_id,'name_zh',name_zh,'name_en',name_en,
                           'aliases',aliases,'ins_or_e_number',ins_or_e_number)
                           FROM public.additives ORDER BY record_id;""")
        self.additives = {row["record_id"]: row for row in additives}
        self.names = defaultdict(set)
        self.official_names = defaultdict(set)
        self.codes = defaultdict(set)
        for row in additives:
            for name in (row["name_zh"], row["name_en"]):
                if name:
                    self.official_names[normalize(name)].add(row["record_id"])
            for name in (row["name_zh"], row["name_en"], *strings(row.get("aliases"))):
                if value := normalize(name):
                    self.names[value].add(row["record_id"])
            for part in re.split(r"[,，;；/、\n]+", row.get("ins_or_e_number") or ""):
                if code := code_value(part):
                    self.codes[code].add(row["record_id"])

    def resolve(self, request):
        if request.record_id:
            return [request.record_id] if request.record_id in self.additives else []
        if request.additive:
            term = normalize(request.additive)
            return sorted(self.names.get(term, set()) | self.codes.get(code_value(term), set()))
        question = normalize(request.question)
        candidates = set()
        for pattern in re.finditer(r"(?<![a-z\d])(?:ins|e)(\d{3,4}[a-z]?(?:\([ivx]+\))?)(?![a-z\d])",
                                   unicodedata.normalize("NFKC", request.question).lower().replace("INS ", "INS").replace("ins ", "ins")):
            candidates.update(self.codes.get(pattern[1], ()))
        matches = []
        for name, ids in self.names.items():
            if (len(name) >= 3 or len(name) >= 2 and name in self.official_names) and name in question:
                start = question.find(name)
                matches.append((start, start + len(name), ids))
        for start, end, ids in matches:
            if not any(a <= start and b >= end and (a, b) != (start, end) for a, b, _ in matches):
                candidates.update(ids)
        return sorted(candidates)

    def scan_additives(self, package):
        mapped, unresolved = {}, []
        for item in package.ingredients_detail:
            if item.isAdditive is not True and str(item.isAdditive).lower() != "true":
                continue
            if item.inDatabase is False:
                unresolved.append({"label": item.name, "reason": "scan_not_matched"})
                continue
            if item.record_id:
                matches = {item.record_id} if item.record_id in self.additives else set()
                if item.officialName and item.record_id not in self.official_names.get(normalize(item.officialName), set()):
                    matches = set()
            elif item.officialName:
                matches = self.official_names.get(normalize(item.officialName), set())
            else:
                matches = self.names.get(normalize(item.name), set())
            if len(matches) != 1:
                unresolved.append({"label": item.name, "reason": "ambiguous_name" if matches else "no_exact_match"})
                continue
            key = next(iter(matches))
            labels = mapped.setdefault(key, [])
            if item.name not in labels:
                labels.append(item.name)
        return mapped, unresolved

    def search(self, request, topic, record_id, vector):
        publishers = set(request.publishers or re.findall(r"jecfa|efsa|codex|gsfa|iarc", request.question.upper(), re.I))
        if "國際癌症研究" in request.question:
            publishers.add("IARC")
        publishers = {p.upper() for p in publishers} if topic == "safety" else set()
        indices = [i for i, row in enumerate(self.entries) if row["topic"] == topic
                   and (topic != "safety" or record_id in row["record_ids"])
                   and (not publishers or row["publisher"] in publishers)]
        if not indices:
            return []
        scores = self.vectors[indices] @ vector
        ordered = [indices[i] for i in np.argsort(-scores, kind="stable")]
        selected = []
        if topic == "processing" and re.search(r"算|判斷|成分|配料|是否|怎麼看", request.question):
            criteria = next((i for i in ordered if self.entries[i]["page"] == 12
                             and "practical way" in self.entries[i]["text"]), None)
            if criteria is not None:
                selected.append(criteria)
        if len(publishers) > 1 and request.limit > 1:
            for publisher in sorted(publishers):
                match = next((i for i in ordered if self.entries[i]["publisher"] == publisher), None)
                if match is not None:
                    selected.append(match)
        for i in ordered:
            if len(selected) >= request.limit:
                break
            if i not in selected and any(
                (self.entries[i]["source_url"], self.entries[i]["page"]) ==
                (self.entries[j]["source_url"], self.entries[j]["page"]) for j in selected
            ):
                continue
            if i not in selected:
                selected.append(i)
        return [{**self.entries[i], "source_url": NOVA_SOURCE} if topic == "processing" else self.entries[i]
                for i in selected]

def direct_lookup(record_id, topic, limit):
    if not re.fullmatch(r"ADD-\d{4}", record_id):
        raise ValueError("Invalid database record ID")
    if topic == "additive_info":
        return db(f"""SELECT json_build_object('record_id',record_id,'topic','additive_info','publisher','TFDA',
                   'source_url','{LABEL_SOURCE}','title','TFDA food additives open dataset',
                   'name_zh',name_zh,'name_en',name_en,'category',category,'text',food_tech_purpose)
                   FROM public.additives WHERE record_id='{record_id}';""")
    if topic == "regulation":
        return db(f"""SELECT json_build_object('record_id',record_id,'topic','regulation','publisher','TFDA',
                  'source_url','{LABEL_SOURCE}','title','TFDA food additives open dataset',
                  'text',food_tech_purpose) FROM public.additives WHERE record_id='{record_id}'
                  AND NULLIF(btrim(food_tech_purpose),'') IS NOT NULL;""")
    return db(f"""SELECT json_build_object('record_id',l.record_id,'topic','specification','publisher','TFDA',
                  'title',d.title,'source_url',d.source_url,'page',u.page_number,'text',u.body_text,
                  'extraction_status',u.extraction_status)
                  FROM public.additive_specification_links l
                  JOIN public.additive_specification_documents d USING (source_url)
                  JOIN public.additive_specification_units u USING (source_url)
                  WHERE l.record_id='{record_id}'
                  ORDER BY (u.extraction_status <> 'ok'),d.source_url,u.page_number
                  LIMIT {int(limit)};""")

@asynccontextmanager
async def lifespan(app):
    app.state.search = Search()
    app.state.full_corpus = FullCorpus()
    yield

app = FastAPI(title="FoodScanIoT Agent Evidence", version="1.0.0", lifespan=lifespan)

@app.get("/health")
def health():
    """Report the active local index."""
    return {"status": "ready", "index": app.state.search.counts, "additives": len(app.state.search.additives),
            "full_corpus": app.state.full_corpus.manifest}


@app.post("/search_all", operation_id="foodscan_search_local_corpus")
def search_all(request: CorpusQuery):
    """Search every extracted local passage, including documents needing review.

    These results retain their document type and review flags. A hit alone
    establishes neither a food safety assessment nor a current legal standard.
    """
    candidates = app.state.search.resolve(request)
    if request.package is not None:
        mapped, _ = app.state.search.scan_additives(request.package)
        candidates = [identifier for identifier in candidates if identifier in mapped] if candidates else list(mapped)
        if not candidates:
            return {"status": "no_confirmed_package_additives", "evidence": []}
        evidence = []
        for identifier in candidates[:PACKAGE_ADDITIVE_LIMIT]:
            evidence.extend(app.state.full_corpus.search(request.question, record_id=identifier, limit=request.limit,
                            publishers={request.publisher} if request.publisher else None, source_url=request.source_url))
        return {"status": "ok" if evidence else "no_evidence", "evidence": evidence}
    if (request.record_id or request.additive) and len(candidates) != 1:
        return {"status": "needs_additive", "evidence": []}
    record_id = candidates[0] if len(candidates) == 1 else None
    evidence = app.state.full_corpus.search(request.question, record_id=record_id, limit=request.limit,
                publishers={request.publisher} if request.publisher else None, source_url=request.source_url)
    return {"status": "ok" if evidence else "no_evidence", "evidence": evidence}


@app.get("/sources", operation_id="foodscan_list_local_sources")
def sources():
    """List every indexed original URL and all upstream URLs missing local text."""
    corpus = app.state.full_corpus
    return {"indexed_sources": corpus.catalog(), "missing_local_text": corpus.manifest["unindexed_manifest_urls"]}

@app.post("/query", operation_id="foodscan_find_evidence")
def query(request: Query):
    """Resolve the additive and retrieve official evidence for consumer questions. Returns sources, not a generated verdict."""
    question = request.question.strip()
    if not question:
        raise HTTPException(422, "Question cannot be blank")
    search = app.state.search
    topics = list(dict.fromkeys(request.topics or [topic for topic, rule in ROUTING.items()
                                                   if re.search(rule, question, re.I)]))
    if request.topics is None and ("labeling" in topics or "processing" in topics) and "nutrition" in topics:
        if not re.search(r"健康|攝取|參考值|nutri.score", question, re.I):
            topics.remove("nutrition")
    if request.topics is None and "nutrition" in topics and re.search(r"健康|nutri.score", question, re.I):
        topics.remove("nutrition")
        topics.insert(0, "nutrition")
    wants_additives = bool(ADDITIVE_TOPICS.intersection(topics))
    candidates = search.resolve(request) if wants_additives or "reference" in topics or request.record_id or request.additive else []
    if (request.topics is None and candidates and "safety" in topics and "nutrition" in topics
            and not re.search(r"營養|控鈉|熱量|蛋白質|飽和脂肪|nutri.score|每日.*(?:鈉|攝取)", question, re.I)):
        # Sodium in an additive name is not a question about dietary sodium.
        topics.remove("nutrition")
    mapped, unresolved = search.scan_additives(request.package) if request.package else ({}, [])
    context_status = None
    if request.package is not None:
        if candidates or request.record_id or request.additive:
            selected = [id for id in candidates if id in mapped]
            context_status = "not_matched_in_package" if not selected else None
        else:
            selected = list(mapped)
            context_status = "no_confirmed_package_additives" if not selected else None
    else:
        selected = candidates if len(candidates) == 1 else []
        context_status = "ambiguous_additive" if candidates and not selected else "needs_additive"
    omitted = selected[PACKAGE_ADDITIVE_LIMIT:]
    selected = selected[:PACKAGE_ADDITIVE_LIMIT]
    record_id = selected[0] if len(selected) == 1 else None
    response = {"status": "ok", "topics": topics, "additive": search.additives.get(record_id),
                "candidates": [search.additives[id] for id in candidates[:12]], "results": [],
                "package": {
                    "name": request.package.product_info.name if request.package.product_info else None,
                    "barcode": request.package.barcode or (request.package.product_info.barcode if request.package.product_info else None),
                    "matched_additives": [{"record_id": id, "name_zh": search.additives[id]["name_zh"], "label_names": names}
                                          for id, names in mapped.items()],
                    "unresolved_additives": unresolved,
                    "queried_record_ids": selected if wants_additives else [],
                    "remaining_record_ids": omitted if wants_additives else [],
                } if request.package is not None else None,
                "nutrition_grade": request.nutri_score if "nutrition" in topics else None,
                "label_daily_reference": {"publisher": "TFDA", "source_url": LABEL_REFERENCE_URL,
                                          "values": LABEL_DAILY_REFERENCE} if "nutrition" in topics else None,
                "instructions": {
                    "package": "Only discuss additives matched to the current scan. Unresolved items and unreadable ingredients require confirmation. Do not infer absence or estimate exposure from the ingredient list.",
                    "safety": "Treat passages as source evidence; verify authority, year, substance, scope and food use. Missing dose or intake cannot support a product exposure verdict.",
                    "regulation": "Use the source and stated food categories, limits and exceptions. Check effective text when determining legal compliance.",
                    "nutrition": "Use the provided Nutri-Score first, if available. Cite references and distinguish label reference values from population-specific DRIs; do not calculate from unreviewed tables.",
                    "processing": "Use observed ingredients and cite NOVA criteria. If the ingredient list is incomplete, report insufficient evidence.",
                }}
    if not topics:
        response["status"] = "needs_topic"
        return response
    vector = None
    for topic in topics:
        scoped = topic in ADDITIVE_TOPICS or topic == "reference" and (bool(selected) or request.package is not None)
        if scoped and not selected:
            response["results"].append({"topic": topic, "status": context_status, "evidence": []})
            continue
        for item_id in selected if scoped else [None]:
            try:
                if topic in DIRECT_TOPICS:
                    evidence = direct_lookup(item_id, topic, request.limit)
                    if topic == "specification":
                        complete = app.state.full_corpus.search(question, topic, item_id, request.limit)
                        if complete:
                            evidence = [complete[0], *evidence][:request.limit]
                else:
                    if vector is None:
                        vector = next(search.model.embed(["query: " + question]))
                    evidence = search.search(request, topic, item_id, vector)
                    publishers = set(request.publishers or [p.upper() for p in re.findall(r"jecfa|efsa|codex|gsfa|iarc", question, re.I)]) if topic == "safety" else set()
                    if topic == "safety" and "國際癌症研究" in question:
                        publishers.add("IARC")
                    source_url = None
                    source_prefix = None
                    if topic == "reference":
                        if re.search(r"pubchem", question, re.I):
                            publishers = {"PubChem"}
                        if re.search(r"pubmed", question, re.I):
                            source_prefix = "https://pubmed.ncbi.nlm.nih.gov/"
                        if re.search(r"openfoodtox", question, re.I):
                            source_url = "https://www.efsa.europa.eu/en/data-report/chemical-hazards-database-openfoodtox"
                    expanded = question
                    if item_id:
                        expanded += " " + (search.additives[item_id].get("name_en") or "")
                    complete = app.state.full_corpus.search(expanded, topic, item_id, request.limit,
                                                           publishers, source_url, source_prefix,
                                                           request.assessment_focus and topic == "safety")
                    if publishers:
                        complete = [row for row in complete if row["publisher"] in publishers]
                    if complete and request.assessment_focus and topic == "safety":
                        pool = [*complete, *evidence]
                        evidence = []
                        represented = set()
                        for passage in pool:
                            if passage["publisher"] not in represented:
                                evidence.append(passage)
                                represented.add(passage["publisher"])
                        evidence.extend(passage for passage in pool if passage not in evidence)
                    elif complete and len(publishers) <= 1:
                        evidence = [complete[0], *evidence]
                    unique = []
                    seen = set()
                    for passage in evidence:
                        key = (passage["source_url"], passage.get("page"))
                        if key not in seen:
                            unique.append(passage)
                            seen.add(key)
                    evidence = unique[:request.limit]
            except (subprocess.SubprocessError, OSError) as error:
                raise HTTPException(503, "Local PostgreSQL is unavailable") from error
            response["results"].append({"topic": topic, "record_id": item_id,
                                        "status": "ok" if evidence else "no_evidence", "evidence": evidence})
    if all(r["status"] != "ok" for r in response["results"]):
        response["status"] = "needs_evidence_or_context"
    return response

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8765)
