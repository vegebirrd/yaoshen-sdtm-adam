"""Dependency-light local HTTP server for the PoC workbench."""

from __future__ import annotations

import json
import mimetypes
import csv
import hashlib
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from .agent import TASK_RULES as REQUIRED_RULES, run_review_agent
from .documents import decode_upload, metadata_lineage, parse_define_xml, parse_sas_risks, propose_rules
from .generation import TASKS, generate_sas
from .estimand import review_estimands
from .llm import configured, model_prompt_metadata, review_with_model, safe_model_config
from .sdtm_review import (
    _rule_candidates,
    _validate_documents,
    analyze_sdtm_review,
    assess_sensitivity_readiness,
    has_study_orr_spec,
    generate_existing_adam_analysis_program,
    generate_sdtm_program,
    generate_sensitivity_program,
)
from .study_sensitivity import generate_study_sensitivity_programs
from .sensitivity import generate_sensitivity_candidate, inspect_primary_program, snapshot_uploaded_primary
from .sensitivity_plan import prepare_plan, generate_plan
from .validation import compare_csv, inspect_sas_log
# 导入增强功能模块
from .integration import (
    analyze_sdtm_review_enhanced,
    generate_sdtm_program_enhanced,
    handle_material_update,
    trace_efficacy_endpoints,
)
from .ai_traceability import get_tracer
from .impact_analysis import get_impact_analyzer


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
MAX_REQUEST_BYTES = 20 * 1024 * 1024


def _validate_ai_sensitivity_suggestions(
    suggestions: object,
    rules_by_id: dict[str, dict],
    confirmed_rule_ids: set[str],
    primary_text: str,
    defined_fields: set[tuple[str, str]],
    adjustment: dict[str, str],
) -> tuple[list[dict], list[str]]:
    """Verify model suggestions before showing them as usable candidates.

    The model is allowed to propose text, but only exact source quotations and
    unique source-code locations are returned as accepted candidates.  Invalid
    suggestions are reported to the reviewer and are never passed to the SAS
    generator.
    """
    if not isinstance(suggestions, list):
        return [], ["模型返回的敏感性分析建议不是列表。"]
    accepted: list[dict] = []
    blockers: list[str] = []
    dangerous = re.compile(
        r"(?im)^\s*(?:%include\b|%sysexec\b|systask\b|call\s+system\b|"
        r"x\s+[^=]|filename\b[^;]*\b(?:pipe|url|email)\b|proc\s+(?:http|soap)\b)"
    )
    for index, item in enumerate(suggestions[:10], 1):
        if not isinstance(item, dict):
            blockers.append(f"第 {index} 条模型建议不是对象，已丢弃。")
            continue
        text_limits = {"rule_id": 120, "evidence_quote": 4000, "before": 20000,
                       "after": 20000, "affected_step": 500, "rationale": 1000}
        if any(not isinstance(item.get(key), str) or not item[key].strip() or len(item[key]) > limit for key, limit in text_limits.items()):
            blockers.append(f"第 {index} 条建议的规则、解释或代码缺失或格式不合要求，已丢弃。")
            continue
        rule_id = item["rule_id"].strip()
        rule = rules_by_id.get(rule_id)
        quote = str(item.get("evidence_quote", "")).strip()
        before = str(item.get("before", ""))
        after = str(item.get("after", ""))
        if rule_id not in confirmed_rule_ids or not rule:
            blockers.append(f"第 {index} 条建议未关联当前已确认规则，已丢弃。")
            continue
        normalized_quote = re.sub(r"\s+", " ", quote).casefold()
        normalized_rule = re.sub(r"\s+", " ", str(rule.get("text", ""))).casefold()
        if not quote or normalized_quote not in normalized_rule:
            blockers.append(f"第 {index} 条建议的 SAP 引文无法在原文中回查，已丢弃。")
            continue
        if len(list(re.finditer(re.escape(before.strip()), primary_text))) != 1:
            blockers.append(f"第 {index} 条建议的主程序片段无法唯一定位，已丢弃。")
            continue
        if before.strip() == after.strip() or dangerous.search(after) or re.search(r"(?i)\b(?:datalines4?|cards4?|parmcards4?)\s*;", after):
            blockers.append(f"第 {index} 条建议的替换代码为空或包含外部调用，已丢弃。")
            continue
        fields = item.get("field_references")
        if not isinstance(fields, list) or len(fields) > 30 or any(
            not isinstance(field, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*", field)
            or tuple(field.upper().split(".")) not in defined_fields for field in fields
        ):
            blockers.append(f"第 {index} 条建议未按要求声明来源字段，或列出的字段未在本轮 ADaM 定义中找到，已丢弃。")
            continue
        uncertainties = item.get("uncertainties", [])
        if not isinstance(uncertainties, list) or uncertainties:
            blockers.append(f"第 {index} 条建议仍有未解决条件，已暂缓采用。")
            continue
        accepted.append({
            **{key: item[key] for key in text_limits},
            **adjustment,
            "field_references": fields,
            "rule_id": rule_id,
            "evidence_verified": True,
            "code_location_verified": True,
            "status": "待人工确认",
            "rule_source": rule.get("source", ""),
            "rule_location": rule.get("location", ""),
        })
    if not accepted and not blockers:
        blockers.append("模型没有返回可核验的敏感性分析建议。")
    return accepted, blockers


def _completed_lineage_snapshot() -> dict:
    results_dir = WEB / "experiment-results"
    summary = json.loads((results_dir / "实验摘要.json").read_text(encoding="utf-8"))
    nodes: dict[str, dict] = {}
    edges = []
    unresolved = []

    def add_node(identifier: str, source_file: str) -> None:
        if not identifier or identifier in nodes:
            return
        kind_version, dataset, variable = identifier.split(".", 2)
        kind, material_version = kind_version.split("@", 1)
        nodes[identifier] = {
            "id": identifier,
            "kind": kind,
            "dataset": dataset,
            "variable": variable,
            "label": f"{dataset}.{variable}",
            "label_text": "",
            "material_version": material_version,
            "source_file": source_file,
            "type": "",
            "origin_text": "",
        }

    csv_path = results_dir / "来源关系候选.csv"
    with csv_path.open("r", encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            if row["status"] == "define.xml 明示来源":
                add_node(row["from"], row["source_file"])
                add_node(row["to"], row["source_file"])
                source_version = row["from"].split("@", 1)[1].split(".", 1)[0]
                target_version = row["to"].split("@", 1)[1].split(".", 1)[0]
                edges.append({
                    "from": row["from"],
                    "to": row["to"],
                    "evidence": row["evidence"],
                    "source_file": row["source_file"],
                    "status": row["status"],
                    "source_material_version": source_version,
                    "target_material_version": target_version,
                })
            else:
                add_node(row["to"], row["source_file"])
                unresolved.append({
                    "target": row["to"],
                    "origin_text": row["evidence"],
                    "source_file": row["source_file"],
                    "status": row["status"],
                })

    return {
        "run_id": "20261127",
        "source": "20261127 实验结果 · define.xml 静态解析",
        "summary": summary,
        "lineage": {"nodes": list(nodes.values()), "edges": edges, "unresolved": unresolved},
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "StatsReviewPoC/0.2"

    def log_message(self, fmt: str, *args: object) -> None:
        print("[http] " + fmt % args)

    def _json(self, status: int, payload: object) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        # Keep one user-facing workbench and route legacy pages to Zhihang.
        if path in {"/index.html", "/enhanced", "/enhanced.html"}:
            self.send_response(302)
            self.send_header("Location", "/")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/api/health":
            model_config = safe_model_config()
            return self._json(200, {
                "ok": True,
                "mode": "local PoC",
                "llm_configured": configured(),
                "llm_status": "configured_not_connection_tested" if configured() else "not_configured",
                "llm_model": model_config["model_name"],
                "llm_endpoint_host": model_config["endpoint_host"],
                "sas_execution": False,
                "enhanced_features": True,
            })
        if path == "/api/tasks":
            return self._json(200, {"tasks": TASKS})
        if path == "/api/experiment/lineage":
            try:
                return self._json(200, _completed_lineage_snapshot())
            except (OSError, KeyError, ValueError, json.JSONDecodeError) as error:
                return self._json(500, {"error": f"读取已完成实验来源关系失败：{error}"})

        # 新增的增强功能查询端点
        if path == "/api/ai/manifests":
            # 列出AI调用清单
            tracer = get_tracer()
            manifests = tracer.list_manifests(limit=50)
            return self._json(200, {"manifests": manifests})

        if path.startswith("/api/ai/manifest/"):
            # 获取特定AI调用清单
            invocation_id = path.split("/")[-1]
            try:
                tracer = get_tracer()
                manifest = tracer.get_manifest(invocation_id)
                return self._json(200, manifest.to_dict())
            except ValueError as e:
                return self._json(404, {"error": str(e)})

        if path.startswith("/api/impact/checklist/"):
            # 获取材料变化重新核验清单
            material_id = unquote(path.split("/")[-1])
            analyzer = get_impact_analyzer()
            checklist = analyzer.get_revalidation_checklist(material_id)
            return self._json(200, checklist)
        asset = "zhihang-workbench.html" if path == "/" else unquote(path).lstrip("/")
        target = (WEB / asset).resolve()
        if WEB.resolve() not in target.parents and target != WEB / "index.html":
            return self._json(404, {"error": "not found"})
        if not target.is_file():
            return self._json(404, {"error": "not found"})
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(str(target))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_REQUEST_BYTES:
            raise ValueError("请求体为空或超过 20 MiB")
        data = json.loads(self.rfile.read(length))
        if not isinstance(data, dict):
            raise ValueError("请求必须是 JSON 对象")
        return data

    def do_POST(self) -> None:
        try:
            body = self._body()
            path = urlparse(self.path).path
            if path == "/api/analyze":
                docs = [decode_upload(item) for item in body.get("documents", [])]
                define = {"datasets": [], "variables": [], "variable_count": 0}
                for document in docs:
                    if document["kind"] == "xml" and "ItemGroupDef" in document["text"]:
                        try:
                            define = parse_define_xml(document["text"])
                            break
                        except Exception:
                            continue
                sas = "\n".join(d["text"] for d in docs if d["kind"] == "sas")
                return self._json(200, {"documents": [{"filename": d["filename"], "kind": d["kind"], "characters": len(d["text"]), "preview": d["text"][:3000]} for d in docs], "define": define, "rules": propose_rules(docs), "sas_risks": parse_sas_risks(sas), "lineage": metadata_lineage(define, sas), "privacy": "文件只在服务内存中处理；没有调用外部模型或执行 SAS。"})
            if path == "/api/ai-review":
                if body.get("no_clinical_data_attested") is not True:
                    raise ValueError("请确认所选材料不含受试者记录或临床结果数据。")
                if body.get("model_use_confirmed") is not True:
                    raise ValueError("请明确确认已获准将选中的规则材料发送给模型服务。")
                model_source_indices = body.get("model_source_indices", [])
                if not isinstance(model_source_indices, list) or not model_source_indices or any(type(index) is not int for index in model_source_indices):
                    raise ValueError("请选择允许发送给模型的方案/SAP 文本文件")
                docs, _ = _validate_documents([decode_upload(item) for item in body.get("documents", [])])
                eligible = {
                    index for index, doc in enumerate(docs)
                    if doc.get("role") in {"screened_rules", "report_methods"}
                    and doc.get("kind") in {"txt", "md", "docx", "pdf"}
                }
                if any(index not in eligible for index in model_source_indices):
                    raise ValueError("模型只接受明确授权的 SAP / 规则材料，不接受 SAS、define.xml 或其他文件")
                return self._json(200, review_with_model([docs[index] for index in model_source_indices]))
            if path == "/api/agent-review":
                if body.get("no_clinical_data_attested") is not True:
                    raise ValueError("请确认所选材料仅含定义、规则文字和 SAS 源码，不含受试者记录或临床结果数据。")
                use_model = body.get("use_model", False)
                if not isinstance(use_model, bool):
                    raise ValueError("use_model 必须为布尔值 true 或 false")
                if use_model and body.get("model_use_confirmed") is not True:
                    raise ValueError("请明确确认已获准将选中的规则文字或 SAS 源码发送给模型服务。")
                model_source_indices = body.get("model_source_indices", [])
                if not isinstance(model_source_indices, list) or any(type(index) is not int for index in model_source_indices):
                    raise ValueError("model_source_indices 必须是文件序号列表")
                docs = [decode_upload(item) for item in body.get("documents", [])]
                return self._json(200, run_review_agent(
                    docs,
                    body.get("task", "baseline"),
                    use_model,
                    model_source_indices,
                    body.get("model_task", "rule_candidates"),
                ))
            if path in {"/api/sdtm/analyze", "/api/sdtm/generate", "/api/sdtm/sensitivity", "/api/sdtm/sensitivity-readiness", "/api/sdtm/generate-sensitivity-candidate", "/api/sdtm/inspect-primary-program", "/api/sdtm/sensitivity-ai-suggest", "/api/sdtm/snapshot-primary-material",
                        "/api/sdtm/generate-study-sensitivity", "/api/sdtm/sensitivity-plan",
                        "/api/sdtm/analyze-enhanced", "/api/sdtm/generate-enhanced", "/api/sdtm/generate-analysis",
                        "/api/sdtm/trace", "/api/sdtm/material-change", "/api/sdtm/estimands"}:
                if body.get("no_clinical_data_attested") is not True:
                    raise ValueError("请确认所选材料仅包含元数据、经审评筛选的规则文字和 SAS 源码，不含临床数据记录。")
                docs = [decode_upload(item) for item in body.get("documents", [])]

                if path == "/api/sdtm/estimands":
                    return self._json(200, review_estimands(docs, body))

                # 原有端点
                if path == "/api/sdtm/analyze":
                    return self._json(200, analyze_sdtm_review(docs))
                if path == "/api/sdtm/generate":
                    return self._json(200, generate_sdtm_program(docs, body))
                if path == "/api/sdtm/generate-analysis":
                    return self._json(200, generate_existing_adam_analysis_program(docs, body))
                if path == "/api/sdtm/sensitivity":
                    return self._json(200, generate_sensitivity_program(docs, body))
                if path == "/api/sdtm/generate-sensitivity-candidate":
                    if "scenarios" in body or "plan_id" in body:
                        return self._json(200, generate_plan(docs, body))
                    return self._json(200, generate_sensitivity_candidate(docs, body))
                if path == "/api/sdtm/sensitivity-plan":
                    return self._json(200, prepare_plan(docs, body))
                if path == "/api/sdtm/snapshot-primary-material":
                    if len(docs) != 1:
                        raise ValueError("请为本次调整选择一份主要结果分析 SAS。")
                    return self._json(200, snapshot_uploaded_primary(docs[0]))
                if path == "/api/sdtm/sensitivity-ai-suggest":
                    if body.get("model_use_confirmed") is not True:
                        raise ValueError("请确认已获准将所选规则、元数据和主要程序发送给模型服务。")
                    if body.get("primary_program_reviewed") is not True:
                        raise ValueError("请先确认主要结果程序属于当前研究版本并已人工检查。")
                    primary = body.get("primary_program") or {}
                    if not isinstance(primary, dict):
                        raise ValueError("主要结果程序快照格式无效。")
                    primary_text = str(primary.get("text") or "")
                    if not primary_text:
                        raise ValueError("请先提供主要结果程序快照。")
                    primary_review = inspect_primary_program(primary)
                    primary_hash = primary_review["sha256"]
                    if primary.get("structural_issues") or primary_review["blockers"]:
                        raise ValueError("主要结果程序有结构缺项或占位，请回到程序复核补齐后再调用模型。")
                    adjustment = body.get("adjustment") or {}
                    if not isinstance(adjustment, dict):
                        raise ValueError("调整口径格式无效。")
                    model_adjustment = {}
                    for key, label, limit in (("attribute", "调整属性", 300), ("primary_definition", "主要分析原口径", 1200), ("sensitivity_definition", "敏感性分析调整口径", 1200)):
                        value = adjustment.get(key)
                        if not isinstance(value, str) or not value.strip():
                            raise ValueError(f"请填写{label}，再请求模型建议。")
                        if len(value.strip()) > limit:
                            raise ValueError(f"{label}不能超过 {limit} 个字符。")
                        model_adjustment[key] = value.strip()
                    if model_adjustment["primary_definition"] == model_adjustment["sensitivity_definition"]:
                        raise ValueError("调整口径与主要分析原口径相同，无法形成敏感性分析。")
                    if adjustment.get("specification_confirmed") is not True:
                        raise ValueError("请确认调整属性和两种口径来自本研究获批材料。")
                    docs, notes = _validate_documents(docs)
                    if notes:
                        raise ValueError("；".join(notes))
                    main_sources = [doc["text"].replace("\r\n", "\n").replace("\r", "\n") for doc in docs
                                    if doc["role"] == "main_analysis_sas"]
                    if main_sources and main_sources != [primary_text]:
                        raise ValueError("已登记主程序与所选快照不一致，请重新选择版本。")
                    rules = _rule_candidates(docs)
                    rules_by_id = {str(rule.get("id")): rule for rule in rules}
                    selected_rule_ids = body.get("confirmed_rule_ids", [])
                    if not isinstance(selected_rule_ids, list) or not all(isinstance(item, str) for item in selected_rule_ids):
                        raise ValueError("规则确认记录格式无效。")
                    confirmed_rule_ids = set(selected_rule_ids)
                    if not confirmed_rule_ids.issubset(rules_by_id):
                        raise ValueError("有规则不属于本轮资料，请返回规则审阅重新核对。")
                    if len([r for r in rules if r["id"] in confirmed_rule_ids]) != len(confirmed_rule_ids):
                        raise ValueError("有同名规则材料的多个版本，请先明确本轮使用的版本。")
                    target_rule_id = body.get("target_rule_id")
                    if target_rule_id is not None and (not isinstance(target_rule_id, str)
                                                       or target_rule_id not in confirmed_rule_ids):
                        raise ValueError("请为当前方案选择已核对的调整条款。")
                    if target_rule_id:
                        primary_ids = confirmed_rule_ids - {target_rule_id}
                        if (len(primary_ids) != 1
                                or rules_by_id[next(iter(primary_ids))]["text"].strip() != model_adjustment["primary_definition"]
                                or rules_by_id[target_rule_id]["text"].strip() != model_adjustment["sensitivity_definition"]):
                            raise ValueError("本次模型请求的主分析和调整条款与已核对原文不符，请重新选择。")
                    confirmed_rules = [
                        {key: rule.get(key, "") for key in ("id", "name", "source", "location", "text")}
                        for rule_id, rule in rules_by_id.items()
                        if rule_id in confirmed_rule_ids
                    ]
                    if not confirmed_rules:
                        raise ValueError("请先在规则审阅中确认至少一条 SAP 规则。")
                    define_summaries = []
                    defined_fields: set[tuple[str, str]] = set()
                    context_words = set(re.findall(r"\b[A-Za-z_][A-Za-z_0-9]*\b", "\n".join([
                        primary_text, *model_adjustment.values(), *(rule["text"] for rule in confirmed_rules)
                    ]).upper()))
                    for define_doc in docs:
                        if define_doc.get("role") != "adam_define" or define_doc.get("kind") != "xml":
                            continue
                        parsed_define = parse_define_xml(
                            define_doc.get("text", ""), "adam_define", define_doc.get("filename", "")
                        )
                        fields = [field for field in parsed_define["variables"] if field["dataset"].upper() in context_words]
                        if not fields:
                            continue
                        defined_fields.update((field["dataset"].upper(), field["variable"].upper()) for field in fields)
                        define_summaries.append({
                            "filename": define_doc.get("filename", ""),
                            "metadata_version": parsed_define["metadata_version"],
                            "fields": [
                                {"dataset": field["dataset"], "variable": field["variable"], "label": field["label"][:160], "type": field["type"]}
                                for field in fields
                            ],
                        })
                    if not defined_fields:
                        raise ValueError("未找到相关 ADaM 数据集的字段定义。请核对已上传的 ADaM define.xml，并在调整口径中写明涉及的数据集名。")
                    context = {
                        "primary_program": primary_text,
                        "primary_snapshot_id": primary.get("snapshot_id"),
                        "primary_sha256": primary_hash,
                        "adjustment": model_adjustment,
                        "confirmed_rules": confirmed_rules,
                        "adam_definitions": define_summaries,
                        "instructions": "只提出候选，不自动写回主程序，不运行 SAS。所有建议必须由审阅员确认。",
                    }
                    if target_rule_id:
                        context["target_rule_id"] = target_rule_id
                        context["instructions"] += "仅针对 target_rule_id 提出改动。其他条款用于核对主分析。"
                    context_doc = {
                        "filename": "__sensitivity_context.json",
                        "kind": "json",
                        "role": "sensitivity_context",
                        "text": json.dumps(context, ensure_ascii=False, separators=(",", ":")),
                    }
                    model_documents = [context_doc]
                    prompt_metadata = model_prompt_metadata(model_documents, task="sensitivity_candidate")
                    prompt_config = {
                        "template_version": "review-sensitivity-candidate-v2",
                        "variables": {
                            "confirmed_rule_count": len(confirmed_rules),
                            "target_rule_id": target_rule_id,
                            "confirmed_rule_ids": sorted(confirmed_rule_ids),
                            "primary_snapshot_id": primary.get("snapshot_id"),
                            "prompt_characters": prompt_metadata["prompt_characters"],
                        },
                        "full_prompt_sha256": prompt_metadata["full_prompt_sha256"],
                        "preview": prompt_metadata["preview"],
                        "component_versions": {"sensitivity_candidate": "server-v2"},
                    }
                    tracer = get_tracer()
                    invocation_id = tracer.create_invocation(
                        task_type="sensitivity_candidate",
                        model_config=safe_model_config(),
                        input_materials=[
                            {
                                "filename": item.get("filename", ""),
                                "sha256": item["text_sha256"],
                                "role": "sensitivity_context",
                                "characters": item["characters_sent"],
                            }
                            for item in prompt_metadata["selected_files"]
                        ],
                        prompt_config=prompt_config,
                    )
                    started = time.perf_counter()
                    try:
                        model_result = review_with_model(model_documents, task="sensitivity_candidate")
                    except Exception as exc:
                        tracer.record_output(
                            invocation_id,
                            {"task": "sensitivity_candidate", "status": "request_failed"},
                            output_format="request_status",
                            success=False,
                            error=str(exc)[:240],
                            execution_time_ms=(time.perf_counter() - started) * 1000,
                            provider_request_id=getattr(exc, "request_id", ""),
                            provider_status_code=getattr(exc, "status_code", None),
                        )
                        raise
                    suggestions, blockers = _validate_ai_sensitivity_suggestions(
                        model_result.get("suggestions", []),
                        rules_by_id,
                        {target_rule_id} if target_rule_id else confirmed_rule_ids,
                        primary_text,
                        defined_fields,
                        model_adjustment,
                    )
                    model_blockers = model_result.get("blockers", [])
                    if isinstance(model_blockers, list):
                        blockers.extend(item[:300] for item in model_blockers[:10] if isinstance(item, str) and item.strip())
                    tracer.record_output(
                        invocation_id,
                        {
                            "task": "sensitivity_candidate",
                            "suggestion_count": len(suggestions),
                            "blocker_count": len(blockers),
                        },
                        output_format="verified_sensitivity_candidates",
                        success=True,
                        execution_time_ms=(time.perf_counter() - started) * 1000,
                        provider_request_id=str(model_result.get("request_id", "")),
                        provider_status_code=model_result.get("provider_status_code"),
                    )
                    return self._json(200, {
                        "status": "candidate_review_required" if suggestions else "blocked_no_verified_candidate",
                        "model_status": "succeeded",
                        "model_request_id": model_result.get("request_id", ""),
                        "model_invocation_id": invocation_id,
                        "model": model_result.get("model", ""),
                        "task": "sensitivity_candidate",
                        "prompt_sha256": prompt_metadata["full_prompt_sha256"],
                        "suggestions": suggestions,
                        "blockers": blockers,
                        "note": "模型只提出修改候选；候选未批准、未写回主程序、未执行 SAS，也不代表统计结果已经验证。",
                    })
                if path == "/api/sdtm/inspect-primary-program":
                    return self._json(200, inspect_primary_program(body.get("primary_program") or {}))
                if path == "/api/sdtm/sensitivity-readiness":
                    docs, role_notes = _validate_documents(docs)
                    if not has_study_orr_spec(docs):
                        # The generic planner checks the actual rules and selected snapshot
                        # together. Do not prescribe an unrelated study's fields here.
                        return self._json(200, {
                            "available_methods": ["generic", "manual"],
                            "status": "awaiting_plan_review", "can_generate_study_program": False,
                            "can_execute_or_validate_results": False, "checks": [],
                            "sensitivity_variants": [], "blockers": role_notes,
                            "note": "选择已核对的主分析和调整条款后，按本次主程序实际读入的表核对字段。",
                        })
                    primary = body.get("primary_program") or {}
                    primary_text = str(primary.get("text") or "") if isinstance(primary, dict) else ""
                    primary_hash = hashlib.sha256(primary_text.encode("utf-8")).hexdigest() if primary_text else ""
                    primary_ready = bool(
                        isinstance(primary, dict)
                        and primary.get("snapshot_id")
                        and primary.get("sha256") == primary_hash
                    )
                    if primary_ready:
                        primary_ready = not (primary.get("structural_issues") or inspect_primary_program(primary)["blockers"])
                    readiness = assess_sensitivity_readiness(
                        docs,
                        primary_program_ready=primary_ready,
                        primary_program_source=primary_text if primary_ready else "",
                    )
                    # Method availability is a property of the supplied evidence,
                    # independent of the number of adjustments the reviewer selects.
                    readiness["available_methods"] = ["generic", "manual"]
                    if readiness["sensitivity_variants"] and all(
                        check["ready"] for check in readiness["checks"]
                        if check["key"] in {"adam_definitions", "generator_fields"}
                    ):
                        readiness["available_methods"].append("study")
                    return self._json(200, readiness)
                if path == "/api/sdtm/generate-study-sensitivity":
                    return self._json(200, generate_study_sensitivity_programs(docs, body))

                # 新增的增强功能端点
                if path == "/api/sdtm/analyze-enhanced":
                    result = analyze_sdtm_review_enhanced(docs)
                    return self._json(200, result)

                if path == "/api/sdtm/generate-enhanced":
                    enable_ai_tracing = body.get("enable_ai_tracing", True)
                    result = generate_sdtm_program_enhanced(docs, body, enable_ai_tracing)
                    return self._json(200, result)

                if path == "/api/sdtm/trace":
                    # 追溯主要疗效指标
                    analysis = analyze_sdtm_review(docs)
                    endpoint_specs = body.get("endpoint_specs", [])
                    if not endpoint_specs:
                        raise ValueError("请提供endpoint_specs参数，格式：[{'variable': 'AVAL', 'dataset': 'ADTTE'}]")
                    result = trace_efficacy_endpoints(analysis, endpoint_specs)
                    return self._json(200, result)

                if path == "/api/sdtm/material-change":
                    # 材料变化分析
                    material_id = body.get("material_id")
                    material_role = body.get("material_role")
                    old_sha256 = body.get("old_sha256")
                    new_sha256 = body.get("new_sha256")
                    if not all([material_id, material_role, old_sha256, new_sha256]):
                        raise ValueError("需要提供material_id, material_role, old_sha256, new_sha256")

                    # 获取当前项目状态
                    analysis = analyze_sdtm_review(docs)
                    current_state = {
                        "rules": body.get("prior_rules", analysis.get("rules", [])),
                        "mappings": body.get("mappings", []),
                        "programs": body.get("programs", []),
                        "lineage": analysis.get("lineage", {}),
                        "sensitivity_programs": body.get("sensitivity_programs", []),
                    }

                    result = handle_material_update(
                        material_id, material_role, old_sha256, new_sha256, current_state
                    )
                    return self._json(200, result)
            if path == "/api/sdtm/material-change/revalidated":
                material_id = str(body.get("material_id", ""))
                category = str(body.get("item_category", ""))
                item_ids = body.get("item_ids", [])
                if not material_id:
                    raise ValueError("需要提供 material_id")
                analyzer = get_impact_analyzer()
                analyzer.mark_items_revalidated(material_id, category, item_ids)
                return self._json(200, analyzer.get_revalidation_checklist(material_id))
            if path == "/api/generate":
                task = body.get("task", "")
                confirmed = set(body.get("confirmed_rule_ids", []))
                required = REQUIRED_RULES.get(task, set())
                if not required or not required.issubset(confirmed):
                    missing = sorted(required - confirmed)
                    return self._json(400, {"error": "该任务所需统计规则尚未逐项确认", "missing_rule_ids": missing})
                if task in {"continuous", "binary", "km"} and not body.get("analysis_scope_confirmed"):
                    return self._json(400, {"error": "请确认源数据已按 SAP 限定到目标参数/访视及每位受试者一条分析记录"})
                sas = generate_sas(task, body.get("dataset", ""), body.get("mapping", {}), True)
                return self._json(200, {"sas": sas, "status": "候选程序；未执行或验证", "task_name": TASKS[body["task"]]})
            if path == "/api/log-check":
                return self._json(200, inspect_sas_log(body.get("text", "")))
            if path == "/api/compare":
                return self._json(200, compare_csv(body.get("reference", ""), body.get("candidate", ""), body.get("key_columns", []), body.get("numeric_columns", []), float(body.get("tolerance", 1e-8))))
            return self._json(404, {"error": "not found"})
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            return self._json(400, {"error": str(exc)})
        except Exception as exc:
            return self._json(500, {"error": f"处理失败：{type(exc).__name__}: {exc}"})


def main() -> None:
    port = 8766
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"统计审评 PoC: http://127.0.0.1:{port} (仅本机可访问，Ctrl-C 停止)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭本地服务")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

