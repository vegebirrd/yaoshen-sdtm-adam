"""Evidence-bound, study-agnostic SAS sensitivity candidate generation.

This module applies explicitly reviewed, exact-source edits to a primary SAS
program produced by the preceding workflow stage. It does not infer a
statistical method, execute SAS, or inspect patient-level data.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from bisect import bisect_right
from typing import Any

from .sdtm_review import (
    _has_embedded_clinical_rows,
    _parse_sas_steps,
    _validate_documents,
    _rule_candidates,
    is_test_source,
    primary_source_issues,
)


MAX_PRIMARY_PROGRAM_CHARS = 1_000_000
MAX_PATCHES = 20
MAX_PATCH_CHARS = 20_000

_DANGEROUS_SAS = re.compile(
    r"(?im)(?:^|;)\s*(?:%include\b|%sysexec\b|systask\b|call\s+system\b|"
    r"x\s+[^=]|filename\b[^;]*\b(?:pipe|url|email)\b|proc\s+(?:http|soap)\b)"
)

_NAME = r"[A-Za-z_][A-Za-z0-9_]{0,31}"
_REF = rf"(?:{_NAME}\.)?{_NAME}"
_STRING = r"""(?:'(?:''|[^'])*'|"(?:""|[^"])*")"""
_READ = re.compile(rf"\b(?:set\s+|merge\s+|from\s+|join\s+|data\s*=\s*)({_REF})\b", re.I)
_WRITE = re.compile(rf"(?:^data\s+|\bcreate\s+table\s+|\bout\s*=\s*)({_REF})\b", re.I)


def _mask_sas(source: str, literals: bool = True) -> str:
    """Preserve source offsets, treating * as a comment only at a statement boundary."""
    masked = list(source)
    begin = 0
    token = re.compile(rf"/\*.*?\*/|{_STRING}|;|%?\*", re.S)
    index = 0
    while m := token.search(source, index):
        index = m.end()
        value = m[0]
        if value == ";":
            begin = m.end()
        elif value in {"*", "%*"}:
            if value == "*" and "".join(masked[begin:m.start()]).strip():
                continue
            end = source.find(";", m.end())
            index = len(source) if end < 0 else end + 1
            masked[m.start():index] = " " * (index - m.start())
        elif literals or value.startswith("/*"):
            masked[m.start():m.end()] = " " * len(value)
    return "".join(masked)


def _statements(source):
    masked = _mask_sas(source)
    start = 0
    for stop in re.finditer(";", masked):
        text = masked[start:stop.end()].lstrip()
        start = stop.end()
        if text != ";":
            yield start - len(text), text


def _sas_tokens(source: str) -> list[str]:
    # Keep case and whitespace inside quoted values. Outside strings SAS
    # identifiers are case insensitive, but word boundaries still matter.
    return [s if s[0] in "'\"" else s.casefold()
            for s in re.findall(rf"{_STRING}|\w+|\S", _mask_sas(source, literals=False))]


def _dataset(key):
    return key.upper().removeprefix("WORK.")


def _input_names(text: str):
    """SET/MERGE may name multiple tables with nested WHERE and KEEP options."""
    depth = 0
    for token in re.finditer(rf"[()]|({_REF})(\s*=)?", text):
        if token[0] == "(":
            depth += 1
        elif token[0] == ")":
            depth -= 1
        elif depth == 0:
            if token[2]:  # Remaining values such as END=last are statement options.
                break
            yield _dataset(token[1])


def sas_inventory(source):
    """Static DATA/PROC structure shared by plan preparation and final review."""
    steps = []
    step = None
    for start, text in _statements(source):
        opening = re.match(rf"^(data\s+{_REF}|proc\s+{_NAME})\b", text, re.I)
        if opening:
            step = {"name": opening[0], "start": start, "reads": set(), "writes": set(), "statements": []}
            steps.append(step)
        if step is None:
            continue
        step["end"] = start + len(text)
        step["statements"].append((start, text))
        reads = {_dataset(m[1]) for m in _READ.finditer(text)}
        if step["name"].lower().split() == ["proc", "sql"]:
            # CREATE TABLE A ...; SELECT ... FROM A; are often in one PROC SQL.
            # A is not an external input. Keep same-statement reads of old A.
            reads.difference_update(step["writes"])
        step["reads"].update(reads)
        step["writes"].update(_dataset(m[1]) for m in _WRITE.finditer(text))
        if opening and re.match(r"data\s+", text, re.I):
            step["writes"].update(_input_names(text.split(None, 1)[1].split("/", 1)[0]))
        # Additional inputs to SET and MERGE must not be mistaken for a unique source.
        if re.match(r"(set|merge)\s+", text, re.I):
            step["reads"].update(_input_names(text.split(None, 1)[1]))
        if re.match(r"^(run|quit)\s*;", text, re.I):
            if step["name"].lower().split() == ["proc", "sort"] and not step["writes"]:
                step["writes"].update(step["reads"])  # PROC SORT changes DATA= in place.
            step = None
    return steps


def _change_graph(source: str):
    """Link each read to the most recent preceding write of the same table."""
    steps = sas_inventory(source)
    newlines = [m.start() for m in re.finditer("\n", source)]
    previous, external = {}, {}
    for i, step in enumerate(steps):
        line = 1 + bisect_right(newlines, step["start"])
        step["label"] = f"L{line} · {step['name']}"
        step["parents"], step["children"], step["inputs"] = set(), set(), set()
        for dataset in sorted(step["reads"]):
            if dataset in previous:
                parent = previous[dataset]
                step["parents"].add(parent)
                steps[parent]["children"].add(i)
            else:
                step["inputs"].add(dataset)
                external.setdefault(dataset, line)
        previous.update({name: i for name in step["writes"]})
    # Double-quoted strings may reference macro variables. Single-quoted strings do not.
    code = _mask_sas(source, literals=False)
    code = re.sub(_STRING, lambda m: " " * len(m[0]) if m[0][0] == "'" else m[0], code)
    for match in re.finditer(r"(?i)(?:%[A-Z_]\w*(?=\s*\()|&[A-Z_]\w*)", code):
        external.setdefault(match[0].upper(), 1 + bisect_right(newlines, match.start()))
    return steps, external


def _related_steps(steps, edited, direction):
    seen = set(edited)
    todo = list(edited)
    inputs = set()
    while todo:
        step = steps[todo.pop()]
        if direction == "parents":
            inputs.update(step["inputs"])
        todo.extend(step[direction] - seen)
        seen.update(step[direction])
    return sorted(inputs) + [steps[i]["label"] for i in sorted(seen - edited)]


def annotate_patch_impacts(primary_text: str, candidate: str, patches: list[dict]) -> dict:
    """Annotate known, unique, disjoint edits. Flow references use original lines."""
    steps, baseline = _change_graph(primary_text)
    _, revised = _change_graph(candidate)
    added = [{"reference": name, "line": line} for name, line in revised.items() if name not in baseline]
    warnings = []
    if added:
        warnings.append("新增数据集或宏引用需核实来源和定义：" + "、".join(item["reference"] for item in added))
    if any(v.startswith(("%", "&")) for v in {*baseline, *revised}):
        warnings.append("检测到宏引用。静态分析未展开宏，请核对实际读写和参数。")
    delta, unmatched = 0, False
    for patch in sorted(patches, key=lambda p: primary_text.index(p["before"])):
        start = primary_text.index(patch["before"])
        end = start + len(patch["before"])
        edited = {i for i, s in enumerate(steps) if s["start"] < end and start < s["end"]}
        unmatched |= not edited
        patch.update(
            line_start=_line_for_offset(primary_text, start),
            line_end=_line_for_offset(primary_text, end - 1),
            new_line_start=_line_for_offset(candidate, start + delta),
            new_line_end=_line_for_offset(candidate, start + delta + len(patch["after"]) - 1),
            upstream=_related_steps(steps, edited, "parents"),
            downstream=_related_steps(steps, edited, "children"),
        )
        delta += len(patch["after"]) - len(patch["before"])
    if unmatched:
        warnings.append("有改动未识别到对应 DATA 或 PROC 步骤，请人工核对关联范围。")
    return {"new_dependencies": added, "warnings": warnings}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _line_for_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _required_text(value: Any, label: str, limit: int = 1000) -> str:
    text = str(value if value is not None else "").strip()
    if not text:
        raise ValueError(f"请填写{label}。")
    if len(text) > limit:
        raise ValueError(f"{label}不能超过 {limit} 个字符。")
    return text


def inspect_primary_program(primary: dict[str, Any]) -> dict[str, Any]:
    """Return a reviewable step inventory for a preceding-stage SAS snapshot."""
    source = str(primary.get("text", ""))
    if not source or len(source) > MAX_PRIMARY_PROGRAM_CHARS:
        raise ValueError("主要结果 SAS 程序为空或超过 1,000,000 字符。")
    actual_sha = _sha(source)
    if not primary.get("snapshot_id") or str(primary.get("sha256", "")).lower() != actual_sha:
        raise ValueError("主要结果程序快照编号或 SHA-256 指纹无效，请返回程序复核页重新生成。")
    # Reuse the document-boundary guard even though this is an in-memory
    # intermediate product rather than an uploaded file.
    if _has_embedded_clinical_rows(source):
        raise ValueError("主要结果程序包含内嵌数据行；请移除记录后再进行源码审阅。")
    raw_steps, risks, dependencies = _parse_sas_steps(source, "previous-stage-primary.sas")
    lines = source.splitlines()
    steps = []
    for index, step in enumerate(raw_steps, 1):
        start = max(1, int(step.get("line_start", 1)))
        end = max(start, int(step.get("line_end", start)))
        exact_source = "\n".join(lines[start - 1:end])
        steps.append({
            "id": index,
            "kind": step.get("kind", "未分类语句"),
            "line_start": start,
            "line_end": end,
            "reads": step.get("reads", []),
            "writes": step.get("writes", []),
            "actions": step.get("actions", []),
            "source": exact_source,
            "status": "程序文本拆分候选；宏展开和实际数据流仍待人工核实",
        })
    blockers = primary_source_issues(source)
    return {
        "snapshot_id": str(primary.get("snapshot_id")),
        "sha256": actual_sha,
        "steps": steps,
        "risks": risks,
        "dependencies": dependencies,
        "blockers": blockers,
        "test_source": is_test_source(source),
        "environment_warnings": (
            ["发现 /CHANGE/TO/ 或类似目录占位路径；生成的候选程序运行前须替换为获批环境中的实际路径。"]
            if re.search(r"(?i)(?:/CHANGE/TO/|REPLACE[_ -]?ME|APPROVED/(?:ADAM|SDTM)/PATH)", source)
            else []
        ),
        "note": "按 DATA/PROC 语句边界拆分源码。宏展开、多文件调用和统计语义不能仅凭静态拆分确认。",
    }


def snapshot_uploaded_primary(document: dict[str, Any]) -> dict[str, Any]:
    """Create a versioned baseline from the selected main-analysis material."""
    docs, _ = _validate_documents([document])
    doc = docs[0]
    if doc["role"] != "main_analysis_sas":
        raise ValueError("请选择登记在‘主要结果分析 SAS’栏的研究程序。")
    source = _lf(doc["text"])
    if "[文本已截断：超过 500,000 字符]" in source:
        raise ValueError("主要结果 SAS 超出材料解析上限，不能以截断版本建立快照。")
    digest = _sha(source)
    snapshot = {"text": source, "snapshot_id": f"UPLOADED-{digest[:16]}", "sha256": digest}
    review = inspect_primary_program(snapshot)
    return {
        "program": source,
        "snapshot_id": snapshot["snapshot_id"],
        "program_sha256": digest,
        "source_file": doc["filename"],
        "test_source": review["test_source"],
        "source_sha256": doc.get("sha256", digest),
        "structural_issues": [],
        "static_issues": [],
        "review": review,
    }


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def validate_primary_source(docs: list[dict[str, Any]], primary: dict[str, Any]) -> str:
    """Check the currently selected primary, including an optional uploaded version."""
    if not isinstance(primary, dict) or not isinstance(primary.get("text"), str):
        raise ValueError("主程序快照格式无效，请重新选择。")
    primary_text = str(primary.get("text", ""))
    if not primary_text or len(primary_text) > MAX_PRIMARY_PROGRAM_CHARS:
        raise ValueError("请从前一步选择完整的主要结果 SAS 程序快照（最多 1,000,000 字符）。")
    if not primary.get("snapshot_id"):
        raise ValueError("主要结果程序缺少前一步快照编号；请返回程序复核页重新生成。")
    expected_sha = str(primary.get("sha256", "")).strip().lower()
    actual_sha = _sha(primary_text)
    if not expected_sha or expected_sha != actual_sha:
        raise ValueError("主要结果程序与其 SHA-256 指纹不一致；请重新生成基准程序后再试。")
    uploaded = [doc["text"] for doc in docs if doc.get("role") == "main_analysis_sas"]
    if uploaded and (len(uploaded) != 1 or _lf(uploaded[0]) != _lf(primary_text)):
        raise ValueError("所选主要结果 SAS 与当前快照不一致，请只选择本轮核对的版本。")
    structural_issues = primary.get("structural_issues") or []
    if structural_issues:
        raise ValueError("主要结果程序仍有未完成的结构项，不能作为敏感性分析基准：" + "；".join(str(item) for item in structural_issues[:8]))
    if re.search(r"(?im)^\s*(?:cards|datalines)\s*;", primary_text):
        raise ValueError("主要结果程序含内嵌数据段。请移除受试者记录后再生成候选。")
    issues = primary_source_issues(primary_text)
    if issues:
        raise ValueError("；".join(issues))
    return primary_text


def generate_sensitivity_candidate(documents: list[dict[str, Any]], payload: dict[str, Any]) -> dict[str, Any]:
    """Build an auditable candidate by applying confirmed, exact SAS edits.

    Every edit must identify an approved rule and exact quotation, the affected
    primary-program step, the unique source text to replace, replacement text,
    and a human-provided reason. All edits are located in the original program
    before any replacements are made so overlapping or ambiguous patches fail
    closed.
    """
    docs, role_notes = _validate_documents(documents)
    if role_notes:
        raise ValueError("材料用途尚未确认，不能生成敏感性程序：" + "；".join(role_notes))

    primary = payload.get("primary_program") or {}
    primary_text = validate_primary_source(docs, primary)
    expected_sha = _sha(primary_text)
    if payload.get("primary_program_reviewed") is not True:
        raise ValueError("请先确认已人工检查主要结果程序及其适用研究版本。")

    adjustment = payload.get("adjustment") or {}
    if not isinstance(adjustment, dict):
        raise ValueError("调整口径格式无效。")
    attribute = _required_text(adjustment.get("attribute"), "本次调整的估计目标属性", 300)
    primary_definition = _required_text(adjustment.get("primary_definition"), "主要分析采用的原口径", 1200)
    sensitivity_definition = _required_text(adjustment.get("sensitivity_definition"), "敏感性分析采用的调整口径", 1200)
    if primary_definition == sensitivity_definition:
        raise ValueError("调整口径与主要分析口径相同，未形成敏感性分析变更。")
    if adjustment.get("specification_confirmed") is not True:
        raise ValueError("请确认调整属性和调整口径来自本研究获批材料。")

    rules = _rule_candidates(docs)
    rules_by_id = {rule["id"]: rule for rule in rules}
    confirmed = payload.get("confirmed_rule_ids", [])
    if not isinstance(confirmed, list) or not all(isinstance(item, str) for item in confirmed):
        raise ValueError("本轮已确认规则列表格式无效。")
    confirmed_rule_ids = set(confirmed)
    if not confirmed_rule_ids.issubset(rules_by_id):
        raise ValueError("已确认的规则不属于本轮材料，请重新核对。")
    if len(confirmed_rule_ids) != sum(rule["id"] in confirmed_rule_ids for rule in rules):
        raise ValueError("本轮材料包含多份同名规则来源，无法确定已核对的版本。")
    patches = payload.get("patches") or []
    if not isinstance(patches, list) or not patches or len(patches) > MAX_PATCHES:
        raise ValueError(f"请提供 1 至 {MAX_PATCHES} 项明确的 SAS 代码改动。")

    located: list[dict[str, Any]] = []
    occupied: list[tuple[int, int]] = []
    for index, patch in enumerate(patches, 1):
        if not isinstance(patch, dict):
            raise ValueError(f"第 {index} 项改动格式无效。")
        rule_id = str(patch.get("rule_id", "")).strip()
        rule = rules_by_id.get(rule_id)
        if not rule or rule_id not in confirmed_rule_ids:
            raise ValueError(f"第 {index} 项改动未关联本轮已确认的规则。")
        quote = _required_text(patch.get("evidence_quote"), f"第 {index} 项改动的规则原文", 4000)
        normalized_quote = re.sub(r"\s+", " ", quote).strip().casefold()
        normalized_source = re.sub(r"\s+", " ", str(rule.get("text", ""))).strip().casefold()
        if normalized_quote not in normalized_source:
            raise ValueError(f"第 {index} 项改动的引文无法在所选规则原文中回查。")
        affected_step = _required_text(patch.get("affected_step"), f"第 {index} 项改动影响的程序步骤", 500)
        rationale = _required_text(patch.get("rationale"), f"第 {index} 项改动原因", 1000)
        if not isinstance(patch.get("before"), str) or not isinstance(patch.get("after"), str):
            raise ValueError(f"第 {index} 项改动的前后 SAS 代码均应为文本。")
        before = _required_text(patch.get("before"), f"第 {index} 项要定位的原程序代码", MAX_PATCH_CHARS)
        after = _required_text(patch.get("after"), f"第 {index} 项调整后的 SAS 代码", MAX_PATCH_CHARS)
        if before == after:
            raise ValueError(f"第 {index} 项改动的前后代码完全相同。")
        if _DANGEROUS_SAS.search(_mask_sas(after)):
            raise ValueError(f"第 {index} 项改动新增了外部命令、网络或外部文件调用，已阻止生成。")
        start = primary_text.find(before)
        if start < 0 or primary_text.find(before, start + 1) != -1:
            count = max(2, primary_text.count(before)) if start >= 0 else 0
            raise ValueError(
                f"第 {index} 项原程序片段在主要结果程序中出现 {count} 次，必须恰好出现一次才能安全定位。"
            )
        end = start + len(before)
        if any(start < other_end and other_start < end for other_start, other_end in occupied):
            raise ValueError(f"第 {index} 项改动与其他改动范围重叠；请合并或重新划分程序片段。")
        occupied.append((start, end))
        located.append({
            "index": index,
            "rule_id": rule_id,
            "rule_source": rule.get("source", ""),
            "rule_source_sha256": rule.get("source_sha256", ""),
            "rule_location": rule.get("location", ""),
            "evidence_quote": quote,
            "affected_step": affected_step,
            "rationale": rationale,
            "before": before,
            "after": after,
        })

    candidate = primary_text
    for (start, end), item in sorted(zip(occupied, located), reverse=True):
        candidate = candidate[:start] + item["after"] + candidate[end:]

    test_source = is_test_source(candidate)
    if is_test_source(primary_text) and not test_source:
        raise ValueError("修改不能移除主程序中的测试用途标识。")
    if re.search(r"(?im)(?:^|;)\s*(?:cards|datalines|parmcards)4?\s*;", _mask_sas(candidate)):
        raise ValueError("敏感性程序含内嵌数据段，请移除数据记录。")
    candidate_issues = primary_source_issues(candidate)
    if candidate_issues:
        raise ValueError("敏感性程序仍有未完成项。" + "；".join(candidate_issues))
    if _sas_tokens(candidate) == _sas_tokens(primary_text):
        raise ValueError("只改动了注释、空白或标识符大小写，未改变可执行的 SAS 语句。")
    impact = annotate_patch_impacts(primary_text, candidate, located)
    diff = "".join(difflib.unified_diff(
        primary_text.splitlines(keepends=True),
        candidate.splitlines(keepends=True),
        fromfile=f"primary_{expected_sha[:12]}.sas",
        tofile="sensitivity_candidate.sas",
        n=3,
    ))
    return {
        "test_source": test_source,
        "status": "测试材料 · 候选未运行" if test_source else "通用敏感性 SAS 候选已生成，待独立审阅",
        "program": candidate,
        "program_sha256": _sha(candidate),
        "base_program_sha256": expected_sha,
        "base_snapshot_id": str(primary.get("snapshot_id")),
        "adjustment": {
            "attribute": attribute,
            "primary_definition": primary_definition,
            "sensitivity_definition": sensitivity_definition,
        },
        "confirmed_rule_ids": sorted(confirmed_rule_ids),
        "approval_note": "本 PoC 接收到页面提交的人工确认项，但没有接入服务端用户身份或正式签核系统；应由授权人员复核确认记录。",
        "patches": located,
        "impact": impact,
        "diff": diff,
        "static_review": [
            "已验证主要程序快照编号与 SHA-256 指纹。",
            "每段原代码均在主程序中唯一定位，且各改动范围互不重叠。",
            "已检查新增代码中的常见外部命令和网络调用模式。",
            "上下游引用依据主程序中明确的表读写顺序推断，无法据此确认全部变量依赖。",
            *impact["warnings"],
            "未执行 SAS；本检查不验证 SAS 语法、统计方法或结果正确性。",
        ],
        "materials": [{"filename": doc.get("filename"), "sha256": doc.get("sha256", "")} for doc in docs],
        "execution": "未运行。请在获批 SAS 环境审阅并运行候选程序。",
        "completion_claim": "代码候选及溯源记录已形成；不代表统计方法已批准、SAS 已运行或结果已验证。",
    }
