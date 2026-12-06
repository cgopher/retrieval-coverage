"""把案例目录里的本地 JSON 收成覆盖率脚本的 bundle。不访问网络。"""

from __future__ import annotations

import json
import re
from pathlib import Path

SKIP_NAMES = {"case.json", "import_state.json", "reference_graph.json", "result.json"}
LIST_KEYS = ("items", "records", "hits", "entries", "results", "works", "docs", "documents")
PAPER_HINTS = {"title", "doi", "DOI", "display_name", "pmid", "dc:title"}


def read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def fold_doi(value: object) -> str:
    text = "" if value is None else str(value).strip().lower()
    text = re.sub(r"^https?://(dx\.)?doi\.org/", "", text)
    return re.sub(r"^doi:\s*", "", text).strip()


def as_list(value: object) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    return []


def first_text(value: object) -> str:
    if isinstance(value, list):
        return first_text(value[0] if value else "")
    if isinstance(value, dict):
        return str(value.get("title") or value.get("name") or "")
    return "" if value is None else str(value)


def year_of(item: dict) -> int | None:
    for key in ("year", "publication_year", "pubYear"):
        if item.get(key) not in (None, ""):
            match = re.search(r"\d{4}", str(item[key]))
            return int(match.group(0)) if match else None
    issued = item.get("issued") or item.get("published-print") or item.get("published")
    if isinstance(issued, dict):
        parts = issued.get("date-parts") or []
        if parts and parts[0]:
            return int(parts[0][0])
    if isinstance(issued, int):
        return issued
    for key in ("publication_date", "published_date", "coverDate"):
        if item.get(key):
            match = re.search(r"\d{4}", str(item[key]))
            return int(match.group(0)) if match else None
    return None


def author_of(item: dict) -> str:
    authors = item.get("author") or item.get("authors") or item.get("creators")
    if isinstance(authors, list) and authors:
        first = authors[0]
        if isinstance(first, str):
            return first
        if isinstance(first, dict):
            family = first.get("family") or first.get("creator") or ""
            given = first.get("given") or ""
            nested = first.get("author") if isinstance(first.get("author"), dict) else {}
            return str(family or nested.get("display_name") or given or first.get("name") or "")
    return str(item.get("authorString") or item.get("first_author") or "")


def paper_from(item: dict, origin: str) -> dict:
    doi = fold_doi(item.get("doi") or item.get("DOI") or item.get("dc:identifier"))
    title = first_text(item.get("title") or item.get("display_name") or item.get("dc:title"))
    return {
        "doi": doi,
        "pmid": str(item.get("pmid") or item.get("PMID") or ""),
        "pmcid": str(item.get("pmcid") or item.get("PMCID") or ""),
        "title": title.strip(),
        "year": year_of(item),
        "first_author": author_of(item),
        "abstract": first_text(item.get("abstract") or item.get("abstractText")),
        "origin": origin,
    }


def looks_like_paper(item: object) -> bool:
    return isinstance(item, dict) and any(key in item for key in PAPER_HINTS)


def extract_items(body: object) -> list[dict]:
    if isinstance(body, list):
        return [item for item in body if isinstance(item, dict)]
    if not isinstance(body, dict):
        return []
    message = body.get("message")
    if isinstance(message, dict) and isinstance(message.get("items"), list):
        return [item for item in message["items"] if isinstance(item, dict)]
    result_list = body.get("resultList")
    if isinstance(result_list, dict) and result_list.get("result") is not None:
        return as_list(result_list.get("result"))
    for key in LIST_KEYS:
        if isinstance(body.get(key), list):
            return [item for item in body[key] if isinstance(item, dict)]
    for value in body.values():
        if isinstance(value, list) and any(looks_like_paper(item) for item in value):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            nested = extract_items(value)
            if nested:
                return nested
    return []


def endpoint_id(value: object) -> str:
    if isinstance(value, str):
        return fold_doi(value) or value.strip()
    if isinstance(value, dict):
        return fold_doi(value.get("doi") or value.get("DOI") or value.get("id")) or str(value.get("id") or "")
    return ""


def add_paper(bucket: dict[str, dict], paper: dict) -> None:
    key = paper.get("doi") or paper.get("pmid") or paper.get("title")
    if not key:
        return
    current = bucket.get(key)
    if current is None:
        bucket[key] = paper
        return
    for field in ("title", "year", "first_author", "abstract", "pmid", "pmcid"):
        if not current.get(field) and paper.get(field):
            current[field] = paper[field]


def graph_papers(graph: dict) -> list[dict]:
    found: dict[str, dict] = {}
    for node in as_list(graph.get("nodes")):
        if isinstance(node, dict):
            add_paper(found, paper_from(node, "reference_graph"))
    for edge in as_list(graph.get("edges")):
        if not isinstance(edge, dict):
            continue
        for key in ("from", "to", "source", "target"):
            value = edge.get(key)
            if isinstance(value, dict):
                add_paper(found, paper_from(value, "reference_graph"))
            elif endpoint_id(value):
                add_paper(found, {"doi": endpoint_id(value), "pmid": "", "pmcid": "", "title": "", "year": None, "first_author": "", "abstract": "", "origin": "reference_graph"})
    references = graph.get("references") or graph.get("cites") or {}
    if isinstance(references, dict):
        for source, targets in references.items():
            add_paper(found, {"doi": endpoint_id(source), "pmid": "", "pmcid": "", "title": "", "year": None, "first_author": "", "abstract": "", "origin": "reference_graph"})
            for target in as_list(targets):
                if isinstance(target, dict):
                    add_paper(found, paper_from(target, "reference_graph"))
                else:
                    add_paper(found, {"doi": endpoint_id(target), "pmid": "", "pmcid": "", "title": "", "year": None, "first_author": "", "abstract": "", "origin": "reference_graph"})
    return list(found.values())


def explicit_papers(case: dict) -> list[dict]:
    found = []
    for key in ("reference_items", "known_relevant", "included", "bibliography", "gold_set"):
        for item in as_list(case.get(key)):
            if isinstance(item, dict):
                paper = paper_from(item, key)
                paper["availability"] = item.get("availability") or "eligible"
                paper["import_state"] = item.get("import_state") or ""
                found.append(paper)
    return found


def query_text(request: object, case_query: dict) -> str:
    if isinstance(request, dict):
        for key in ("query", "query.bibliographic", "query.title", "q"):
            if request.get(key):
                return str(request[key])
        if request.get("terms"):
            return " ".join(str(term) for term in request["terms"])
    terms = case_query.get("terms") or []
    if terms:
        return " ".join(str(term) for term in terms)
    return str(case_query.get("text") or case_query.get("q") or "")


def query_field(text: str, request: object) -> str:
    raw = text.upper()
    if isinstance(request, dict) and (request.get("query.title") or request.get("field") == "title"):
        return "title"
    if "TITLE:" in raw and "ABSTRACT:" not in raw:
        return "title"
    return "all"


def source_files(root: Path) -> list[Path]:
    found = []
    for path in sorted(root.rglob("*.json")):
        if path.name in SKIP_NAMES or any(part.startswith(".") for part in path.parts):
            continue
        found.append(path)
    return found


def parse_source(path: Path, root: Path) -> tuple[str, object, list[dict]]:
    payload = read_json(path)
    source = path.parent.name if path.parent != root else path.stem
    request = None
    body = payload
    if isinstance(payload, dict) and any(key in payload for key in ("body", "request", "http_status")):
        source = str(payload.get("source") or source)
        request = payload.get("request")
        body = payload.get("body")
    papers = [paper_from(item, str(path.relative_to(root))) for item in extract_items(body)]
    return source, request, [paper for paper in papers if paper.get("doi") or paper.get("title") or paper.get("pmid")]


def import_sets(payload: object) -> tuple[set[str], set[str]]:
    imported, missing = set(), set()
    if not isinstance(payload, dict):
        return imported, missing
    for key in ("known_ids", "imported_ids", "dois", "imported"):
        for value in as_list(payload.get(key)):
            token = endpoint_id(value)
            if token:
                imported.add(token)
    for key in ("not_imported", "pending", "missing"):
        for value in as_list(payload.get(key)):
            token = endpoint_id(value)
            if token:
                missing.add(token)
    return imported, missing


def reference_rows(papers: list[dict], imported: set[str], missing: set[str]) -> list[dict]:
    rows = []
    seen = set()
    for index, paper in enumerate(papers, start=1):
        doi = paper.get("doi") or ""
        if doi and doi in seen:
            continue
        if doi:
            seen.add(doi)
        state = paper.get("import_state") or ""
        if doi and doi in missing:
            state = "not_imported"
        elif doi and doi in imported and not state:
            state = "imported"
        rows.append({
            "ref_id": "R%s" % index,
            "doi": doi,
            "pmid": paper.get("pmid") or "",
            "pmcid": paper.get("pmcid") or "",
            "title": paper.get("title") or "",
            "year": paper.get("year"),
            "first_author": paper.get("first_author") or "",
            "abstract": paper.get("abstract") or "",
            "availability": paper.get("availability") or "eligible",
            "import_state": state,
            "origin": paper.get("origin") or "case",
        })
    return rows


def load_case_dir(root: Path) -> dict:
    root = Path(root)
    case_path = root / "case.json"
    case = read_json(case_path) if case_path.exists() else {}
    if not isinstance(case, dict):
        case = {}
    graph_path = root / "reference_graph.json"
    graph = read_json(graph_path) if graph_path.exists() else {}
    import_path = root / "import_state.json"
    imported, missing = import_sets(read_json(import_path) if import_path.exists() else {})
    known = {}
    for paper in explicit_papers(case) + (graph_papers(graph) if isinstance(graph, dict) else []):
        add_paper(known, paper)
    parsed = []
    inputs = [str(path.relative_to(root)) for path in (case_path, graph_path, import_path) if path.exists()]
    for path in source_files(root):
        source, request, papers = parse_source(path, root)
        parsed.append((path, source, request, papers))
        inputs.append(str(path.relative_to(root)))
        for paper in papers:
            if paper.get("doi") and paper["doi"] in known:
                add_paper(known, paper)
    if not known:
        raise ValueError("案例目录没有参考集。检索结果不能充当分母")
    case_query = case.get("query") if isinstance(case.get("query"), dict) else {}
    queries = []
    records = []
    for index, (path, source, request, papers) in enumerate(parsed, start=1):
        query_id = "Q%s" % index
        text = query_text(request, case_query)
        queries.append({
            "query_id": query_id,
            "phase": "baseline",
            "field": query_field(text, request),
            "source": source,
            "text": text,
            "year_start": case_query.get("year_from", case_query.get("year_start")),
            "year_end": case_query.get("year_to", case_query.get("year_end")),
        })
        for paper_index, paper in enumerate(papers, start=1):
            records.append({
                "record_id": "%s-%s" % (query_id, paper_index),
                "query_id": query_id,
                "source": source,
                "doi": paper.get("doi") or "",
                "pmid": paper.get("pmid") or "",
                "pmcid": paper.get("pmcid") or "",
                "title": paper.get("title") or "",
                "year": paper.get("year"),
                "first_author": paper.get("first_author") or "",
            })
    if not queries:
        queries.append({
            "query_id": "Q0",
            "phase": "baseline",
            "field": "all",
            "source": "",
            "text": query_text(None, case_query),
            "year_start": case_query.get("year_from"),
            "year_end": case_query.get("year_to"),
        })
    return {
        "case_id": case.get("case_id") or case.get("id"),
        "label": case.get("label") or "",
        "reference_items": reference_rows(list(known.values()), imported, missing),
        "queries": queries,
        "records": records,
        "output_contract": case.get("output_contract"),
        "inputs_read": inputs,
        "index_checked_sources": [],
    }
