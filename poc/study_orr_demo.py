"""Isolated, upload-driven ORR sensitivity demonstration for one study.

Regular SAP/define/source documents are used as analysis specifications. Two
separate, explicitly synthetic CSV files provide demonstration rows. These
files are never added to the ordinary document bundle or sent to an LLM.
Results are calculated locally in Python and are not SAS execution results.
"""

from __future__ import annotations

import base64
import binascii
import csv
import hashlib
import io
import re
from typing import Any

from .documents import parse_define_xml
from .sdtm_review import _validate_documents, analyze_sdtm_review, assess_sensitivity_readiness
from .study_sensitivity import generate_study_sensitivity_programs
from .sensitivity_demo import _clopper_pearson_interval


MAX_CSV_BYTES = 1_000_000
MAX_ADSL_ROWS = 2_000
MAX_ADRS_ROWS = 10_000
SYNTHETIC_ID = re.compile(r"^SYN-[A-Z0-9-]{1,30}$", re.I)

ADSL_COLUMNS = ("USUBJID", "FASFL", "IRCEVFL", "COHORT")
ADRS_COLUMNS = ("USUBJID", "PARAMCD", "AVALC", "RSEVAL", "RSEVALID", "DTYPE")
PARAMETERS = (
    {"paramcd": "ORR07", "bor_paramcd": "BESTOR07", "criterion": "Cheson 2007", "population": "FAS", "flag": "FASFL", "label": "主要分析"},
    {"paramcd": "ORR14", "bor_paramcd": "BESTOR14", "criterion": "Lugano 2014", "population": "FAS", "flag": "FASFL", "label": "敏感性分析 1"},
    {"paramcd": "ORR07", "bor_paramcd": "BESTOR07", "criterion": "Cheson 2007", "population": "IRC 疗效可评价集", "flag": "IRCEVFL", "label": "敏感性分析 2"},
    {"paramcd": "ORR14", "bor_paramcd": "BESTOR14", "criterion": "Lugano 2014", "population": "IRC 疗效可评价集", "flag": "IRCEVFL", "label": "敏感性分析 3"},
)
BOR_LEVELS = ("CR", "PR", "SD", "PD", "NE", "Missing")


def _decode_csv(upload: Any, expected_name: str, columns: tuple[str, ...], row_limit: int) -> tuple[list[dict[str, str]], dict[str, Any]]:
    if not isinstance(upload, dict):
        raise ValueError(f"请单独上传虚构的 {expected_name} 文件。")
    filename = str(upload.get("filename", "")).strip()
    if not filename.lower().endswith(".csv"):
        raise ValueError(f"{expected_name} 必须为 CSV 文件。")
    encoded = upload.get("content_base64")
    if not isinstance(encoded, str) or not encoded or len(encoded) > MAX_CSV_BYTES * 2:
        raise ValueError(f"{expected_name} 为空或超过 1 MB。")
    try:
        content = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError(f"{expected_name} 不是有效的 Base64 CSV 文件。") from error
    if not content or len(content) > MAX_CSV_BYTES:
        raise ValueError(f"{expected_name} 为空或超过 1 MB。")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError(f"{expected_name} 请保存为 UTF-8 编码 CSV。") from error
    reader = csv.DictReader(io.StringIO(text, newline=""))
    header = tuple((value or "").strip().upper() for value in (reader.fieldnames or []))
    if header != columns:
        raise ValueError(f"{filename} 的字段必须按顺序为 {', '.join(columns)}。当前是 {', '.join(header) or '空文件'}。")
    rows: list[dict[str, str]] = []
    for row in reader:
        normalized = {key: str(row.get(key, "") or "").strip() for key in columns}
        if not any(normalized.values()):
            continue
        rows.append(normalized)
        if len(rows) > row_limit:
            raise ValueError(f"{filename} 超过 {row_limit} 行上限。")
    if not rows:
        raise ValueError(f"{filename} 没有数据行。")
    return rows, {"filename": filename, "sha256": hashlib.sha256(content).hexdigest(), "row_count": len(rows)}


def _require_define_fields(documents: list[dict[str, Any]]) -> tuple[dict[str, set[str]], list[dict[str, Any]]]:
    defines = [doc for doc in documents if doc.get("role") == "adam_define"]
    if not defines:
        raise ValueError("请先在本轮资料中上传并解析 ADaM define.xml。")
    fields: dict[str, set[str]] = {}
    parsed = []
    for doc in defines:
        item = parse_define_xml(str(doc.get("text", "")), "adam_define", str(doc.get("filename", "")))
        parsed.append(item)
        for variable in item["variables"]:
            dataset = str(variable.get("dataset", "")).upper()
            name = str(variable.get("variable", "")).upper()
            if dataset and name:
                fields.setdefault(dataset, set()).add(name)
    required = {"ADSL": set(ADSL_COLUMNS), "ADRS": set(ADRS_COLUMNS)}
    gaps = [f"ADaM define.xml 中缺少字段 {dataset}.{field}" for dataset, names in required.items() for field in sorted(names - fields.get(dataset, set()))]
    if gaps:
        raise ValueError("当前上传的 ADaM 定义不支持本演示的字段契约。" + "；".join(gaps))
    return fields, parsed


def _check_sap_and_rules(documents: list[dict[str, Any]], confirmed_rule_ids: Any, selected_rule_id: Any, confirmed: Any) -> tuple[dict[str, Any], dict[str, dict[str, str]]]:
    if confirmed is not True:
        raise ValueError("请先人工核对 SAP 主要 ORR 及三项敏感性分析方案，并确认后再运行演示。")
    rule_docs = [doc for doc in documents if doc.get("role") in {"screened_rules", "report_methods"}]
    if not rule_docs:
        raise ValueError("请先上传 SAP 或经审评筛选的规则材料。")
    normalized = re.sub(r"\s+", " ", " ".join(str(doc.get("text", "")) for doc in rule_docs)).casefold()
    required_terms = ("cheson 2007", "lugano 2014", "sensitivity analysis", "efficacy evaluable set")
    if not all(term in normalized for term in required_terms):
        raise ValueError("本轮 SAP 中没有同时定位到 Cheson、Lugano、敏感性分析和疗效可评价集条款，不能按本演示方案计算。")
    analysis = analyze_sdtm_review(documents)
    rules = {str(rule.get("id")): rule for rule in analysis.get("rules", [])}
    confirmed_ids = set(confirmed_rule_ids) if isinstance(confirmed_rule_ids, list) else set()
    rule_id = str(selected_rule_id or "").strip()
    rule = rules.get(rule_id)
    if not rule or rule_id not in confirmed_ids or rule.get("name") != "敏感性分析":
        raise ValueError("请选择并确认规则审阅中来自本轮 SAP 的敏感性分析规则。")
    readiness = assess_sensitivity_readiness(documents)
    evidence = readiness.get("variant_evidence_candidates", {})
    expected_ids = {"lugano_fas", "cheson_ircev", "lugano_ircev"}
    if set(evidence) != expected_ids:
        raise ValueError("系统未能从 SAP 中分别定位三项敏感性分析原文，请先核对 PDF 文字提取和章节内容。")
    return rule, evidence


def _primary_program(common: dict[str, str], sha_basis: str, rule_id: str) -> dict[str, str]:
    cohort = str(common["cohort_value"]).replace("'", "''")
    return f"""/*
SYNTHETIC ORR DEMONSTRATION PRIMARY PROGRAM CANDIDATE
This is a demo-only primary analysis anchor generated from this run's confirmed SAP and field mapping.
It is not the applicant's official analysis program. It has NOT been executed or validated in SAS.
Confirmed SAP rule: {rule_id}
Input metadata and mapping fingerprint: {sha_basis}
*/
libname adam "&ADAM_PATH";
data work._demo_fas;
  set adam.adsl;
  where upcase(strip(FASFL))='Y' and strip(COHORT)='{cohort}';
run;
proc sql;
  create table work._demo_orr07 as
  select p.USUBJID, r.AVALC as ORR
  from work._demo_fas as p left join adam.adrs as r
    on p.USUBJID=r.USUBJID
   and upcase(strip(r.PARAMCD))='ORR07'
   and strip(r.RSEVAL)='独立评估者'
   and strip(r.RSEVALID)='肿瘤学家'
   and strip(r.DTYPE)='派生';
quit;
proc freq data=work._demo_orr07;
  tables ORR / missing;
  title 'Synthetic primary ORR demonstration: IRC / Cheson 2007 / FAS';
run;
"""


def _synthetic_rows(adsl_upload: Any, adrs_upload: Any, cohort_value: str) -> tuple[list[dict[str, str]], list[dict[str, str]], dict[str, Any]]:
    adsl, adsl_info = _decode_csv(adsl_upload, "ADSL", ADSL_COLUMNS, MAX_ADSL_ROWS)
    adrs, adrs_info = _decode_csv(adrs_upload, "ADRS", ADRS_COLUMNS, MAX_ADRS_ROWS)
    adsl_ids: set[str] = set()
    cohort_rows: list[dict[str, str]] = []
    for index, row in enumerate(adsl, 1):
        subject = row["USUBJID"]
        if not SYNTHETIC_ID.fullmatch(subject):
            raise ValueError(f"ADSL 第 {index} 行编号必须以 SYN- 开头，避免混入真实受试者编号。")
        if subject in adsl_ids:
            raise ValueError(f"ADSL 中 {subject} 重复，演示要求一名受试者一行。")
        adsl_ids.add(subject)
        for flag in ("FASFL", "IRCEVFL"):
            if row[flag].upper() not in {"Y", "N"}:
                raise ValueError(f"ADSL.{flag} 只能使用 Y 或 N。")
        if row["COHORT"] == cohort_value:
            cohort_rows.append(row)
    if not cohort_rows:
        raise ValueError("ADSL 中没有匹配已确认 Cohort 1 取值的合成受试者。")
    for index, row in enumerate(adrs, 1):
        subject = row["USUBJID"]
        if not SYNTHETIC_ID.fullmatch(subject):
            raise ValueError(f"ADRS 第 {index} 行编号必须以 SYN- 开头。")
        if subject not in adsl_ids:
            raise ValueError(f"ADRS 中的 {subject} 不在 ADSL 中，不能建立受试者关联。")
        if row["PARAMCD"] not in {"ORR07", "BESTOR07", "ORR14", "BESTOR14"}:
            raise ValueError(f"ADRS.PARMCD={row['PARAMCD']} 不在本演示允许的四个 ORR/BOR 参数内。")
        if row["PARAMCD"].startswith("ORR") and row["AVALC"].casefold() not in {"是", "否", ""}:
            raise ValueError("ADRS ORR 参数的 AVALC 只能是‘是’、‘否’或缺失。")
        if row["PARAMCD"].startswith("BESTOR") and row["AVALC"].upper() not in {"CR", "PR", "SD", "PD", "NE", ""}:
            raise ValueError("ADRS BOR 参数的 AVALC 只能是 CR、PR、SD、PD、NE 或缺失。")
    return cohort_rows, adrs, {"adsl": adsl_info, "adrs": adrs_info, "cohort_subjects": len(cohort_rows)}


def _analysis_result(population: list[dict[str, str]], response_rows: list[dict[str, str]], spec: dict[str, str], common: dict[str, str]) -> dict[str, Any]:
    population_rows = [row for row in population if row[spec["flag"]].upper() == "Y"]
    ids = {row["USUBJID"] for row in population_rows}
    relevant_params = {spec["paramcd"], spec["bor_paramcd"]}
    selected = [row for row in response_rows if row["USUBJID"] in ids
                and row["PARAMCD"] in relevant_params
                and row["RSEVAL"] == common["assessor_value"]
                and row["RSEVALID"] == common["assessor_id_value"]
                and row["DTYPE"] == common["derived_type_value"]]
    by_subject_param: dict[tuple[str, str], str] = {}
    duplicates: list[str] = []
    for row in selected:
        key = (row["USUBJID"], row["PARAMCD"])
        if key in by_subject_param:
            duplicates.append(f"{key[0]}/{key[1]}")
        by_subject_param[key] = row["AVALC"]
    if duplicates:
        raise ValueError("ADRS 存在受试者+参数重复记录，未擅自去重：" + "、".join(duplicates[:8]))
    responses = {subject: by_subject_param.get((subject, spec["paramcd"]), "") for subject in ids}
    bor = {subject: (by_subject_param.get((subject, spec["bor_paramcd"]), "").upper() or "Missing") for subject in ids}
    denominator = len(ids)
    responders = sum(value.casefold() == common["response_yes_value"].casefold() for value in responses.values())
    if denominator:
        lower, upper = _clopper_pearson_interval(responders, denominator)
        percent = responders / denominator * 100
        ci_low, ci_high = lower * 100, upper * 100
    else:
        percent = ci_low = ci_high = None
    bor_counts = {level: sum(value == level for value in bor.values()) for level in BOR_LEVELS}
    missing_orr = sum(not value for value in responses.values())
    inconsistent = []
    for subject in ids:
        bor_value = bor[subject]
        orr_value = responses[subject].casefold()
        if orr_value and ((orr_value == common["response_yes_value"].casefold()) != (bor_value in {"CR", "PR"})):
            inconsistent.append(subject)
    return {
        "analysis": spec["label"], "criteria": spec["criterion"], "population": spec["population"],
        "population_flag": spec["flag"], "responders": responders, "denominator": denominator,
        "orr_percent": percent, "ci_lower_percent": ci_low, "ci_upper_percent": ci_high,
        "missing_orr_records": missing_orr, "bor_counts": bor_counts,
        "status": "N=0，比例和置信区间不可计算" if denominator == 0 else "已由合成 CSV 动态计算",
        "data_warnings": [f"{subject} 的 ORR 与 BOR 值不一致" for subject in inconsistent],
    }


def run_study_orr_synthetic_demo(documents: list[dict[str, Any]], payload: dict[str, Any]) -> dict[str, Any]:
    """Compute this study's ORR primary/sensitivity variants from uploaded fake rows."""
    docs, role_notes = _validate_documents(documents)
    if role_notes:
        raise ValueError("材料用途尚未确认：" + "；".join(role_notes))
    _require_define_fields(docs)
    selected_rule, evidence = _check_sap_and_rules(
        docs,
        payload.get("confirmed_rule_ids"),
        payload.get("sensitivity_rule_id"),
        payload.get("sap_variants_confirmed"),
    )
    if payload.get("synthetic_data_confirmed") is not True:
        raise ValueError("请确认 ADSL/ADRS CSV 中全部为虚构记录，且所有受试者编号均以 SYN- 开头。")
    common = {
        "cohort_value": str(payload.get("cohort_value", "")).strip(),
        "assessor_value": str(payload.get("assessor_value", "")).strip(),
        "assessor_id_value": str(payload.get("assessor_id_value", "")).strip(),
        "derived_type_value": str(payload.get("derived_type_value", "")).strip(),
        "response_yes_value": str(payload.get("response_yes_value", "")).strip(),
    }
    if any(not value for value in common.values()):
        raise ValueError("请填写并核对 Cohort 1、IRC 评估者、派生类型和 ORR 应答值。")
    population, responses, provenance = _synthetic_rows(payload.get("synthetic_adsl"), payload.get("synthetic_adrs"), common["cohort_value"])
    analysis_results = [_analysis_result(population, responses, spec, common) for spec in PARAMETERS]
    primary_rate = analysis_results[0]["orr_percent"]
    for result in analysis_results:
        if primary_rate is None or result["orr_percent"] is None:
            result["difference_from_primary_pp"] = None
            result["ci_overlaps_primary"] = None
        else:
            result["difference_from_primary_pp"] = result["orr_percent"] - primary_rate
            result["ci_overlaps_primary"] = (
                result["ci_lower_percent"] <= analysis_results[0]["ci_upper_percent"]
                and analysis_results[0]["ci_lower_percent"] <= result["ci_upper_percent"]
            )

    materials_basis = sorted((doc["filename"], doc.get("role", ""), doc.get("sha256", "")) for doc in docs)
    material_digest = hashlib.sha256(repr(materials_basis).encode("utf-8")).hexdigest()
    primary_program = _primary_program(common, material_digest, str(selected_rule["id"]))
    primary_sha = hashlib.sha256(primary_program.encode("utf-8")).hexdigest()
    primary_snapshot = "synthetic-primary-" + hashlib.sha256((primary_sha + material_digest).encode()).hexdigest()[:16]
    variant_ids = ("lugano_fas", "cheson_ircev", "lugano_ircev")
    variant_rule_ids = {variant_id: str(selected_rule["id"]) for variant_id in variant_ids}
    variant_quotes = {variant_id: evidence[variant_id]["quote"] for variant_id in variant_ids}
    generation = generate_study_sensitivity_programs(docs, {
        "primary_program": {"text": primary_program, "sha256": primary_sha, "snapshot_id": primary_snapshot},
        "base_program_sha256": primary_sha,
        "primary_program_reviewed": True,
        "confirmed_rule_ids": list(payload.get("confirmed_rule_ids", [])),
        "variant_rule_ids": variant_rule_ids,
        "variant_evidence_quotes": variant_quotes,
        "common": {
            "study_id": "Synthetic ORR demo linked to current study materials",
            "subject_variable": "USUBJID", "cohort_variable": "COHORT",
            "cohort_value": common["cohort_value"], "population_flag_value": "Y",
            "assessor_variable": "RSEVAL", "assessor_value": common["assessor_value"],
            "assessor_id_variable": "RSEVALID", "assessor_id_value": common["assessor_id_value"],
            "response_yes_value": common["response_yes_value"],
            "derived_type_variable": "DTYPE", "derived_type_value": common["derived_type_value"],
            "sap_confirmed": True, "population_confirmed": True, "response_confirmed": True,
            "assessor_confirmed": True, "cohort_confirmed": True,
        },
        "tumor_reduction": None,
    })
    warnings = [warning for item in analysis_results for warning in item["data_warnings"]]
    return {
        "synthetic_only": True,
        "title": "本轮材料关联的合成 ORR 敏感性演示",
        "engine": "本地 Python 读取本轮单独上传的合成 ADSL/ADRS CSV；未运行 SAS，未调用 AI。",
        "method": "ADSL 独立提供 FAS/疗效可评价集分母；ADRS 按 ORR/BOR 参数、IRC 评估者及派生类型筛选。ORR 以‘是’计应答，双侧 95% Clopper–Pearson 精确区间。",
        "warning": "所有受试者记录均应为虚构。结果只用于系统操作演示，不是本研究真实结果、SAS 运行结果或经验证结论。方案 1 的靶病灶变化统计未纳入本次简化演示。",
        "provenance": {**provenance, "rule_id": selected_rule["id"], "rule_source": selected_rule.get("source", ""), "rule_location": selected_rule.get("location", ""), "materials": materials_basis, "primary_program_snapshot": primary_snapshot, "primary_program_sha256": primary_sha},
        "primary_program": primary_program,
        "primary_program_snapshot_id": primary_snapshot,
        "primary_program_sha256": primary_sha,
        "analyses": analysis_results,
        "sensitivity_programs": generation["programs"],
        "generation_note": generation["note"],
        "warnings": warnings,
        "execution": "未运行 SAS。",
        "validation": "未进行独立 SAS 结果复核。",
    }
