#!/usr/bin/env python3
"""在冻结参考集上计算覆盖率、漏检类别和补检收益。只使用标准库。"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from case_loader import load_case_dir

WIDE_FIELDS = {"title_abstract", "all"}
UNUSABLE = {"retracted", "unavailable", "identifier_conflict"}
STOP = {
    "a", "an", "the", "of", "and", "or", "for", "in", "on", "with", "to",
    "from", "by", "using", "via", "into", "over", "under", "between", "than",
    "then", "this", "that", "these", "those", "at", "as", "is", "are", "was",
    "were", "be", "been", "being",
}


def load_class_ids() -> list[str]:
    path = Path(__file__).resolve().parents[1] / "taxonomy.yaml"
    return re.findall(r"(?m)^  - id: ([a-z_]+)", path.read_text(encoding="utf-8"))


def fold(value: object) -> str:
    text = unicodedata.normalize("NFKC", "" if value is None else str(value))
    return text.strip().lower()


def norm_doi(value: object) -> str:
    text = fold(value)
    text = re.sub(r"^https?://(dx\.)?doi\.org/", "", text)
    text = re.sub(r"^doi:\s*", "", text)
    return text.strip()


def norm_pmid(value: object) -> str:
    digits = re.sub(r"\D", "", "" if value is None else str(value))
    return digits


def norm_pmcid(value: object) -> str:
    text = fold(value).replace(" ", "")
    text = re.sub(r"^pmc", "", text)
    return re.sub(r"\D", "", text)


def norm_title(value: object) -> str:
    text = fold(value)
    text = re.sub(r"[^\w]+", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def latin_tokens(value: object) -> set[str]:
    text = fold(value)
    return {
        token
        for token in re.findall(r"[a-z0-9]{4,}", text)
        if token not in STOP
    }


def cjk_compact(value: object) -> str:
    return "".join(re.findall(r"[\u4e00-\u9fff]", fold(value)))


def has_content(text: object) -> bool:
    return bool(latin_tokens(text)) or len(cjk_compact(text)) >= 2


def terms_hit(query_text: object, target_text: object) -> bool:
    if not has_content(query_text):
        return False
    query_latin = latin_tokens(query_text)
    target_latin = latin_tokens(target_text)
    query_cjk = cjk_compact(query_text)
    target_cjk = cjk_compact(target_text)
    latin_ok = (not query_latin) or query_latin <= target_latin
    cjk_ok = len(query_cjk) < 2 or query_cjk in target_cjk
    return latin_ok and cjk_ok


def surname(value: object) -> str:
    text = fold(value)
    if not text:
        return ""
    if "," in text:
        return re.sub(r"[^\w]+", "", text.split(",", 1)[0], flags=re.UNICODE)
    parts = [part for part in re.split(r"\s+", text) if part]
    return re.sub(r"[^\w]+", "", parts[-1], flags=re.UNICODE)


def identity_key(item: dict) -> str:
    doi = norm_doi(item.get("doi"))
    if doi:
        return "doi:" + doi
    pmid = norm_pmid(item.get("pmid"))
    if pmid:
        return "pmid:" + pmid
    pmcid = norm_pmcid(item.get("pmcid"))
    if pmcid:
        return "pmcid:" + pmcid
    year = item.get("year")
    return "title:%s|%s|%s" % (norm_title(item.get("title")), year, surname(item.get("first_author")))


def require_items(bundle: dict) -> list[dict]:
    items = bundle.get("reference_items")
    if not isinstance(items, list) or not items:
        raise ValueError("参考集为空，拒绝用检索结果充当分母")
    seen = set()
    for item in items:
        ref_id = item.get("ref_id")
        has_id = norm_doi(item.get("doi")) or norm_pmid(item.get("pmid")) or norm_pmcid(item.get("pmcid"))
        if not ref_id or (not str(item.get("title") or "").strip() and not has_id):
            raise ValueError("参考条目缺少 ref_id，且没有题名或标识符")
        if ref_id in seen:
            raise ValueError("参考条目 ref_id 重复: %s" % ref_id)
        seen.add(ref_id)
    return items


def validate_queries(raw: object) -> list[dict]:
    if not isinstance(raw, list):
        raise ValueError("queries 必须是列表")
    seen = set()
    queries = []
    for query in raw:
        query_id = query.get("query_id")
        phase = query.get("phase")
        if not query_id or phase not in {"baseline", "supplement"}:
            raise ValueError("查询缺少 query_id，或 phase 不是 baseline/supplement")
        if query_id in seen:
            raise ValueError("query_id 重复: %s" % query_id)
        seen.add(query_id)
        queries.append(query)
    return queries


def validate_records(raw: object, queries: list[dict]) -> list[dict]:
    if not isinstance(raw, list):
        raise ValueError("records 必须是列表")
    known = {query["query_id"] for query in queries}
    seen = set()
    for record in raw:
        record_id = record.get("record_id")
        if not record_id or record_id in seen:
            raise ValueError("检索记录缺少 record_id 或编号重复")
        if record.get("query_id") not in known:
            raise ValueError("检索记录指向未知查询: %s" % record.get("query_id"))
        seen.add(record_id)
    return raw


def freeze_reference(items: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    grouped: dict[str, list[dict]] = {}
    order: list[str] = []
    for item in sorted(items, key=lambda row: str(row["ref_id"])):
        key = identity_key(item)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(item)
    frozen, duplicates, conflicts = [], [], []
    for key in order:
        group = grouped[key]
        titles = {norm_title(item.get("title")) for item in group}
        if len(group) > 1 and len(titles) > 1 and not key.startswith("title:"):
            for item in group:
                conflicts.append(copy_item(item, "identifier_conflict"))
            continue
        frozen.append(group[0])
        for extra in group[1:]:
            duplicates.append({
                "ref_id": extra["ref_id"],
                "duplicate_of": group[0]["ref_id"],
                "identity_key": key,
            })
    return frozen, duplicates, conflicts


def copy_item(item: dict, availability: str) -> dict:
    copied = dict(item)
    copied["availability"] = availability
    return copied


def role_of(item: dict) -> str:
    if item.get("availability") in UNUSABLE:
        return "unusable"
    if item.get("import_state") == "not_imported":
        return "not_imported"
    return "searchable"


def year_in(year: int, query: dict) -> bool:
    start = query.get("year_start")
    end = query.get("year_end")
    if start is not None and year < start:
        return False
    if end is not None and year > end:
        return False
    return True


def authors_ok(item: dict, record: dict) -> bool:
    left = surname(item.get("first_author"))
    right = surname(record.get("first_author"))
    return not left or not right or left == right


def dois_clash(item: dict, record: dict) -> bool:
    left = norm_doi(item.get("doi"))
    right = norm_doi(record.get("doi"))
    return bool(left and right and left != right)


def match_rule(item: dict, record: dict) -> str:
    if norm_doi(item.get("doi")) and norm_doi(item.get("doi")) == norm_doi(record.get("doi")):
        return "doi"
    if norm_pmid(item.get("pmid")) and norm_pmid(item.get("pmid")) == norm_pmid(record.get("pmid")):
        return "pmid"
    if norm_pmcid(item.get("pmcid")) and norm_pmcid(item.get("pmcid")) == norm_pmcid(record.get("pmcid")):
        return "pmcid"
    if not norm_title(item.get("title")) or norm_title(item.get("title")) != norm_title(record.get("title")):
        return ""
    if dois_clash(item, record) or not authors_ok(item, record):
        return ""
    if item.get("year") is None or record.get("year") is None:
        return ""
    if abs(int(item["year"]) - int(record["year"])) > 1:
        return ""
    return "title_author_year"


def query_map(queries: list[dict]) -> dict[str, dict]:
    return {query["query_id"]: query for query in queries}


def matches(item: dict, records: list[dict], queries: list[dict], phase: str | None) -> list[dict]:
    found = []
    known = query_map(queries)
    for record in records:
        query = known[record["query_id"]]
        if phase is not None and query.get("phase") != phase:
            continue
        rule = match_rule(item, record)
        if rule:
            found.append({"record": record, "query": query, "rule": rule})
    return found


def anomaly_pair(item: dict, record: dict) -> bool:
    if match_rule(item, record) or norm_title(item.get("title")) != norm_title(record.get("title")):
        return False
    if not norm_title(item.get("title")):
        return False
    year_gap = None
    if item.get("year") is not None and record.get("year") is not None:
        year_gap = abs(int(item["year"]) - int(record["year"]))
    author_clash = surname(item.get("first_author")) and surname(record.get("first_author")) and not authors_ok(item, record)
    return dois_clash(item, record) or bool(author_clash) or (year_gap is not None and year_gap > 1)


def find_anomaly(item: dict, records: list[dict], queries: list[dict]) -> dict | None:
    known = query_map(queries)
    for record in records:
        if anomaly_pair(item, record):
            return {"record": record, "query": known[record["query_id"]]}
    return None


def year_outside(item: dict, queries: list[dict]) -> bool:
    year = item.get("year")
    if year is None or not queries:
        return False
    bounded = [query for query in queries if query.get("year_start") is not None or query.get("year_end") is not None]
    if not bounded or len(bounded) < len(queries):
        return False
    return all(not year_in(int(year), query) for query in bounded)


def applicable_queries(item: dict, queries: list[dict]) -> list[dict]:
    present = item.get("present_in_sources")
    chosen = []
    for query in queries:
        if isinstance(present, list) and present and query.get("source") not in present:
            continue
        if item.get("year") is not None and (query.get("year_start") is not None or query.get("year_end") is not None):
            if not year_in(int(item["year"]), query):
                continue
        chosen.append(query)
    return chosen


def broad_text(item: dict) -> str:
    keywords = " ".join(item.get("keywords") or [])
    return " ".join([str(item.get("title") or ""), str(item.get("abstract") or ""), keywords])


def searched_text(item: dict, field: str) -> str:
    if field == "title":
        return str(item.get("title") or "")
    if field == "keywords":
        return " ".join(item.get("keywords") or [])
    return broad_text(item)


def field_narrow_query(item: dict, queries: list[dict]) -> dict | None:
    for query in queries:
        if query.get("field") in WIDE_FIELDS or not has_content(query.get("text")):
            continue
        if terms_hit(query.get("text"), broad_text(item)) and not terms_hit(query.get("text"), searched_text(item, query.get("field") or "")):
            return query
    return None


def misses_terms(item: dict, queries: list[dict]) -> bool:
    if not has_content(item.get("title")) or not any(has_content(query.get("text")) for query in queries):
        return False
    return not any(terms_hit(query.get("text"), broad_text(item)) for query in queries if has_content(query.get("text")))


def class_row(item: dict, miss_class: str, query: dict | None, source: str, evidence: str, record_id: str = "") -> dict:
    return {
        "ref_id": item["ref_id"],
        "miss_class": miss_class,
        "query_id": None if query is None else query.get("query_id"),
        "field": None if query is None else query.get("field"),
        "source": source,
        "record_id": record_id,
        "evidence": evidence,
    }


def anomaly_is_identity_problem(item: dict, anomaly: dict) -> bool:
    query = anomaly["query"]
    return terms_hit(query.get("text"), searched_text(item, query.get("field") or "title"))


def classify_miss(item: dict, queries: list[dict], records: list[dict], checked: object) -> dict:
    baseline = [query for query in queries if query.get("phase") == "baseline"]
    anomaly = find_anomaly(item, records, queries)
    if anomaly and anomaly_is_identity_problem(item, anomaly):
        record = anomaly["record"]
        evidence = "查询词已落到检索字段，但记录 %s 与参考条目标识、年份或作者冲突，拒绝并成命中。" % record.get("record_id")
        return class_row(item, "id_anomaly", anomaly["query"], str(anomaly["query"].get("source") or ""), evidence, str(record.get("record_id") or ""))
    if year_outside(item, baseline):
        windows = ["%s:%s-%s" % (query["query_id"], query.get("year_start"), query.get("year_end")) for query in baseline]
        evidence = "年份 %s 落在全部基线查询窗口之外：%s" % (item.get("year"), "，".join(windows))
        return class_row(item, "time_window", baseline[0] if baseline else None, ",".join(sorted({str(query.get("source") or "") for query in baseline})), evidence)
    present = item.get("present_in_sources")
    if isinstance(checked, list) and checked and isinstance(present, list):
        if not present:
            evidence = "已核对来源索引 %s，其中没有该标识。" % ",".join(checked)
            return class_row(item, "source_absent", baseline[0] if baseline else None, ",".join(checked), evidence)
        queried = {str(query.get("source") or "") for query in baseline if query.get("source")}
        if queried and not (set(present) & queried):
            evidence = "索引显示收录于 %s，基线查询只覆盖 %s。" % (",".join(present), ",".join(sorted(queried)))
            return class_row(item, "source_not_queried", baseline[0] if baseline else None, ",".join(present), evidence)
    applicable = applicable_queries(item, baseline)
    narrow = field_narrow_query(item, applicable)
    if narrow:
        evidence = "查询 %s 的词出现在摘要或关键词中，但字段 %s 覆盖不到。" % (narrow["query_id"], narrow.get("field"))
        return class_row(item, "field_narrow", narrow, str(narrow.get("source") or ""), evidence)
    if misses_terms(item, applicable):
        evidence = "适用查询的内容词没有出现在题名、摘要或关键词中。"
        query = next(query for query in applicable if has_content(query.get("text")))
        return class_row(item, "query_gap", query, str(query.get("source") or ""), evidence)
    missing = "缺少可归因的查询" if not applicable else "查询词已覆盖检索字段，但结果中没有命中记录"
    return class_row(item, "unattributed", applicable[0] if applicable else None, "", missing)


def slim_hit(item: dict, found: dict, state: str) -> dict:
    query = found["query"]
    record = found["record"]
    return {
        "ref_id": item["ref_id"],
        "state": state,
        "match_rule": found["rule"],
        "record_id": record.get("record_id"),
        "query_id": query.get("query_id"),
        "field": query.get("field"),
        "source": query.get("source"),
        "phase": query.get("phase"),
    }


def judge_item(item: dict, queries: list[dict], records: list[dict], checked: object) -> dict:
    kind = role_of(item)
    if kind != "searchable":
        return {"item": item, "role": kind, "baseline": None, "final": None, "miss": None}
    baseline = matches(item, records, queries, "baseline")
    final = matches(item, records, queries, None)
    miss = None if baseline else classify_miss(item, queries, records, checked)
    return {"item": item, "role": kind, "baseline": baseline[0] if baseline else None, "final": final[0] if final else None, "miss": miss}


def score_supplements(judged: list[dict], queries: list[dict], records: list[dict]) -> list[dict]:
    seen = {row["item"]["ref_id"] for row in judged if row["baseline"]}
    scored = []
    for query in queries:
        if query.get("phase") != "supplement":
            continue
        new_ids = []
        for row in judged:
            if row["role"] != "searchable":
                continue
            found = matches(row["item"], records, queries, None)
            own = [item for item in found if item["query"]["query_id"] == query["query_id"]]
            ref_id = row["item"]["ref_id"]
            if own and ref_id not in seen:
                new_ids.append(ref_id)
                seen.add(ref_id)
        scored.append({
            "query_id": query["query_id"],
            "text": query.get("text"),
            "field": query.get("field"),
            "source": query.get("source"),
            "new_reference_hits": new_ids,
            "marginal_gain": len(new_ids),
            "counts_as_improvement": bool(new_ids),
        })
    return scored


def collect_extras(items: list[dict], records: list[dict]) -> list[dict]:
    extras = []
    for record in records:
        if any(match_rule(item, record) or anomaly_pair(item, record) for item in items):
            continue
        extras.append({
            "record_id": record.get("record_id"),
            "query_id": record.get("query_id"),
            "source": record.get("source"),
            "title": record.get("title"),
            "doi": norm_doi(record.get("doi")),
        })
    return extras


def rejected_near_matches(items: list[dict], records: list[dict], queries: list[dict]) -> list[dict]:
    known = query_map(queries)
    rows = []
    for item in items:
        for record in records:
            if not anomaly_pair(item, record):
                continue
            query = known[record["query_id"]]
            rows.append({
                "ref_id": item["ref_id"],
                "record_id": record.get("record_id"),
                "query_id": query.get("query_id"),
                "source": query.get("source"),
                "reason": "题名相同，但标识、年份或作者冲突",
            })
    return rows


def coverage_block(hits: int, denominator: int) -> dict:
    return {"hits": hits, "denominator": denominator, "omission": denominator - hits, "basis": "frozen_searchable_reference"}


def assemble(bundle: dict, frozen: list[dict], duplicates: list[dict], conflicts: list[dict], judged: list[dict], supplements: list[dict], records: list[dict]) -> dict:
    searchable = [row for row in judged if row["role"] == "searchable"]
    denominator = len(searchable)
    baseline_hits = [row for row in searchable if row["baseline"]]
    final_hits = [row for row in searchable if row["final"]]
    residuals = []
    baseline_misses = []
    matrix = []
    for row in judged:
        item = row["item"]
        if row["role"] != "searchable":
            matrix.append({"ref_id": item["ref_id"], "state": row["role"], "match_rule": "", "query_id": None, "field": None, "source": item.get("origin")})
            continue
        if row["final"]:
            matrix.append(slim_hit(item, row["final"], "hit"))
        else:
            miss = dict(row["miss"])
            miss["resolved_by"] = None
            residuals.append(miss)
            matrix.append({"ref_id": item["ref_id"], "state": "miss", "miss_class": miss["miss_class"], "query_id": miss["query_id"], "field": miss["field"], "source": miss["source"]})
        if row["miss"]:
            logged = dict(row["miss"])
            logged["resolved_by"] = None if not row["final"] else row["final"]["query"]["query_id"]
            baseline_misses.append(logged)
    version_payload = [{"ref_id": item["ref_id"], "key": identity_key(item), "role": role_of(item)} for item in frozen]
    digest = hashlib.sha256(json.dumps(version_payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    label = bundle.get("label")
    result = {
        "case_id": bundle.get("case_id"),
        "disclaimer": "示例输出，不是正式案例结果" if label == "示例" else "",
        "status": "complete",
        "reference_set": {
            "version": digest,
            "denominator_basis": "frozen_searchable_reference",
            "eligible_count": denominator,
            "items": [{"ref_id": item["ref_id"], "identity_key": identity_key(item), "role": role_of(item), "origin": item.get("origin")} for item in frozen],
            "duplicates": duplicates,
            "identifier_conflicts": [{"ref_id": item["ref_id"]} for item in conflicts],
        },
        "coverage": {
            "baseline": coverage_block(len(baseline_hits), denominator),
            "after_supplement": coverage_block(len(final_hits), denominator),
            "newly_covered": len(final_hits) - len(baseline_hits),
        },
        "hit_matrix": matrix,
        "baseline_misses": baseline_misses,
        "residuals": residuals,
        "supplements": supplements,
        "rejected_near_matches": rejected_near_matches(frozen, records, bundle.get("queries") or []),
        "extras_outside_reference": collect_extras(frozen, records),
        "queries": [{
            "query_id": query.get("query_id"),
            "phase": query.get("phase"),
            "field": query.get("field"),
            "source": query.get("source"),
            "text": query.get("text"),
            "year_start": query.get("year_start"),
            "year_end": query.get("year_end"),
        } for query in bundle.get("queries") or []],
        "uncertainty": uncertainty_notes(judged, duplicates, conflicts),
        "limits": [
            "分母是冻结后的可检索参考集，不是检索结果条数。",
            "脚本不访问实时网络，也不编造全文、被引或收录状态。",
            "撤稿、无法获取、标识冲突和尚未导入不进入分母，但保留在台账中。",
        ],
        "sources": bundle.get("index_checked_sources") or [],
    }
    if any(row.get("miss_class") == "unattributed" for row in residuals):
        result["status"] = "partial"
    if not bundle.get("case_id"):
        result["status"] = "partial"
        result["uncertainty"].append("缺少 case_id")
    return result


def uncertainty_notes(judged: list[dict], duplicates: list[dict], conflicts: list[dict]) -> list[str]:
    notes = []
    if duplicates:
        notes.append("相同标识的重复参考条目已合并，不重复计入分母。")
    if conflicts:
        notes.append("同一标识对应不同题名，整组标为标识冲突，不进入分母。")
    if any(row["role"] == "not_imported" for row in judged):
        notes.append("尚未导入的记录不算检索漏检。")
    if any(row["final"] and row["final"]["rule"] == "title_author_year" for row in judged):
        notes.append("存在仅凭题名、作者和年份匹配的命中，标识符缺失。")
    return notes


def audit(result: dict) -> list[str]:
    violations = []
    allowed = set(load_class_ids())
    coverage = result["coverage"]
    denominator = coverage["baseline"]["denominator"]
    if coverage["after_supplement"]["denominator"] != denominator:
        violations.append("补检前后分母不一致")
    if coverage["baseline"]["basis"] != "frozen_searchable_reference":
        violations.append("覆盖率分母不是冻结参考集")
    searchable_rows = [row for row in result["hit_matrix"] if row["state"] in {"hit", "miss"}]
    if len(searchable_rows) != denominator:
        violations.append("命中矩阵与分母条数不一致")
    if coverage["newly_covered"] != coverage["baseline"]["omission"] - coverage["after_supplement"]["omission"]:
        violations.append("新增覆盖与遗漏下降不一致")
    gained = []
    for supplement in result["supplements"]:
        improved = bool(supplement["new_reference_hits"])
        if supplement["counts_as_improvement"] != improved:
            violations.append("无新增命中却记为补检收益: %s" % supplement["query_id"])
        if supplement["marginal_gain"] != len(supplement["new_reference_hits"]):
            violations.append("边际收益与新增命中条数不一致")
        gained.extend(supplement["new_reference_hits"])
    if len(set(gained)) != coverage["newly_covered"]:
        violations.append("补检新增命中与覆盖增量不一致")
    for miss in result["residuals"] + result["baseline_misses"]:
        if miss["miss_class"] not in allowed:
            violations.append("未知漏检类别: %s" % miss["miss_class"])
        if not miss.get("evidence"):
            violations.append("漏检缺少证据: %s" % miss["ref_id"])
        if miss["miss_class"] != "unattributed" and not miss.get("query_id"):
            violations.append("漏检没有查询编号: %s" % miss["ref_id"])
    return violations


def project_contract(result: dict, contract: object) -> dict:
    result["records"] = result.get("hit_matrix") or []
    result["evidence"] = {
        "queries": result.get("queries") or [],
        "baseline_misses": result.get("baseline_misses") or [],
        "rejected_near_matches": result.get("rejected_near_matches") or [],
        "sources": result.get("sources") or [],
    }
    result["omissions"] = result.get("residuals") or []
    if not isinstance(contract, list):
        return result
    for key in contract:
        if key in result:
            continue
        result[key] = None
        result.setdefault("uncertainty", []).append("output_contract 字段 %s 无法从本地材料得出" % key)
        result["status"] = "partial"
    return result


def analyze(bundle: dict) -> dict:
    items = require_items(bundle)
    queries = validate_queries(bundle.get("queries") or [])
    records = validate_records(bundle.get("records") or [], queries)
    frozen, duplicates, conflicts = freeze_reference(items)
    checked = bundle.get("index_checked_sources")
    judged = [judge_item(item, queries, records, checked) for item in frozen]
    supplements = score_supplements(judged, queries, records)
    result = assemble(bundle, frozen, duplicates, conflicts, judged, supplements, records)
    if bundle.get("inputs_read"):
        result["inputs_read"] = bundle["inputs_read"]
    return project_contract(result, bundle.get("output_contract"))


def write_result(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_bundle(args: argparse.Namespace) -> dict:
    if args.case_dir:
        return load_case_dir(Path(args.case_dir))
    if not args.input:
        raise ValueError("需要 --case-dir 或 --input")
    return json.loads(Path(args.input).read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="计算参考集覆盖率与漏检")
    parser.add_argument("--input")
    parser.add_argument("--case-dir")
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    output = Path(args.output)
    try:
        bundle = load_bundle(args)
        result = analyze(bundle)
    except (OSError, json.JSONDecodeError, ValueError, KeyError, TypeError) as exc:
        write_result(output, {"status": "failed", "error": str(exc), "case_id": None})
        return 2
    violations = audit(result)
    result["audit"] = {"ok": not violations, "violations": violations}
    write_result(output, result)
    return 0 if not violations else 1


if __name__ == "__main__":
    sys.exit(main())
