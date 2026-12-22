"""Metadata-only SDTM-to-ADaM review workflow for the local PoC.

The module preserves the four deliverables and four-stage order in the supplied
design. It parses metadata and source code only; it never reads clinical rows,
calls a model, or executes SAS.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from typing import Any

from .documents import parse_define_xml
from .generation import TASKS, generate_orr_sas, generate_sas, generate_teae_incidence_sas


ALLOWED_ROLES = {
    "sdtm_define": "SDTM define.xml",
    "adam_define": "ADaM define.xml",
    "screened_rules": "经审评筛选的规则摘录",
    "applicant_sas": "申请人 SAS 源码",
    "report_methods": "报告中的方法说明摘录",
    "main_analysis_sas": "主要结果分析 SAS 源码",
    "tfl": "TFL / 结果表",
    "table_shell": "TFL 表壳",
}
ALLOWED_KINDS = {"xml", "sas", "docx", "pdf", "txt", "md"}
SAS_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")
RULE_TERMS = (
    "主要疗效", "主要终点", "估计目标", "estimand", "分析集", "基线", "年龄", "缺失", "访视",
    "衍生", "计算方法", "筛选", "连接", "合并", "删失", "安全性", "治疗组",
)
RULE_TOPIC_PATTERNS = (
    ("分析集", r"\b(?:analysis sets?|population|FAS|SS|safety set|efficacy evaluable set)\b|分析集|安全性分析集"),
    ("人口学变量定义", r"\bage\s*=\s*\("),
    ("基线与访视", r"\b(?:baseline|change from baseline|visit window|unscheduled)\b|基线|访视窗口"),
    ("治疗与给药日期", r"\b(?:first dose|last dose|treatment period|cut-off date|cutoff date)\b|首次给药|末次给药|治疗期间|数据截止"),
    ("主要疗效与应答", r"\b(?:primary endpoint|ORR|BOR|objective response|complete response|CR rate|Cheson|Lugano)\b|主要终点|主要疗效"),
    ("生存终点与删失", r"\b(?:PFS|TTR|DoR|DOR|OS|censor(?:ing)?|Kaplan.?Meier|progression.free survival)\b|删失|生存分析"),
    ("安全性与不良事件", r"\b(?:AE|TEAE|SAE|AESI|CTCAE|MedDRA|SOC|PT|adverse event)\b|不良事件|安全性分析"),
    ("缺失日期与缺失值", r"\b(?:missing|incomplete|imput(?:e|ation)|unknown date)\b|缺失|不完整日期|日期插补"),
    ("实验室分析", r"\b(?:laboratory|CTCAE grade|shift from baseline)\b|实验室|检验指标"),
    ("心电图分析", r"\b(?:ECG|QTcF|QTc|electrocardiogram)\b|心电图"),
    ("生命体征分析", r"\b(?:vital signs|blood pressure|pulse rate|weight)\b|生命体征|血压|脉搏"),
    ("敏感性分析", r"\bsensitivity analysis\b|敏感性分析"),
    ("治疗暴露", r"\b(?:exposure|dose intensity|compliance|dose modification)\b|用药暴露|剂量强度|依从性"),
    ("亚组分析", r"\bsubgroup(?: analysis)?\b|亚组分析"),
    ("COVID-19 分析", r"COVID[- ]?19|新冠"),
)
HIGH_IMPACT_ASSIGNMENTS = {
    "FASFL", "SAFFL", "SAFSFL", "TRTEMFL", "ONTRTFL", "ABLFL", "ANL01FL",
    "TRT01P", "TRT01A", "TRTA", "TRTAN", "AVAL", "AVALC", "BASE", "BASEC",
    "CHG", "PCHG", "CNSR", "ADT", "ADTM", "EVENT",
}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_test_source(source: str) -> bool:
    """Provenance only. Never use a filename or test label to bypass validation."""
    return bool(re.search(
        r"(?i)ZHIHANG_WORKFLOW_DEMO_ONLY|DEMONSTRATION ONLY|DEMO[- ]ONLY|"
        r"SOFTWARE TEST ONLY|SYNTHETIC (?:TEST|ORR)|仅供(?:软件|系统)?流程测试|仅用于(?:流程测试|演示)",
        source,
    ))


def _explicit_template_markers(source: str) -> list[str]:
    """Flag incomplete templates, independently of who generated the source."""
    markers = []
    patterns = (
        (r"(?i)\b(?:poc|proof[- ]of[- ]concept)\s*template\b|PoC\s*模板", "源码注明 PoC 模板"),
        (r"(?i)仅用于\s*PoC", "源码注明仅用于 PoC"),
        (r"(?i)此程序为模板|本程序为模板|模板，需根据实际|template.*adjust", "源码注明需按实际研究补充模板"),
    )
    for pattern, label in patterns:
        if re.search(pattern, source or ""):
            markers.append(label)
    return markers


def _sas_without_comments(source: str) -> str:
    code = re.sub(r"/\*.*?\*/", " ", source, flags=re.S)
    return re.sub(r"(?m)^[ \t]*(?:%?\*)[^;]*;", " ", code)


def _has_unconditional_abort(source: str) -> bool:
    """Keep normal SAS input checks such as %if ... %then %do; %abort ...; %end;."""
    code = re.sub(r'''(?:'(?:''|[^'])*'|"(?:""|[^"])*")''', " ", _sas_without_comments(source))
    guarded_blocks = []
    for statement in code.split(";"):
        statement = statement.strip().lower()
        if re.match(r"^%end\b", statement) and guarded_blocks:
            guarded_blocks.pop()
        if re.search(r"%do\b", statement):
            guarded_blocks.append(bool(re.search(r"%(?:then|else)\s+%do\b", statement)))
        if re.match(r"^%abort\s+cancel\b", statement) and not any(guarded_blocks):
            return True
    return False


def primary_source_issues(source: str) -> list[str]:
    """The same completeness checks apply to every baseline and every method."""
    issues = _explicit_template_markers(source)
    if re.search(r"(?i)(?:\bTODO\b|\bDRAFT ONLY\b|\bNOT RUN\b|\bPLACEHOLDER\b)", source) or _has_unconditional_abort(source):
        issues.append("主程序存在 TODO、占位或中止语句，请先补齐。")
    if "[文本已截断：" in source:
        issues.append("主程序已被截断，请提供完整源码。")
    steps = _parse_sas_steps(source, "primary.sas")[0]
    if not any(step["kind"].startswith(("DATA ", "PROC ")) for step in steps):
        issues.append("主程序未识别出 DATA 或 PROC 步骤。")
    return issues


def study_orr_primary_issues(source: str) -> list[str]:
    """Flag explicit endpoint conflicts in the IRC Cheson/FAS workflow only."""
    issues = primary_source_issues(source)
    code = _sas_without_comments(source)
    if re.search(r"%let\s+(?:out_put|domain)\s*=\s*adrs\s*;", code, re.I) and re.search(
        r"%adam_final\s*\(", code, re.I
    ) and not re.search(r"\b(?:set|from|join|data\s*=)\s*adam\.adrs\b", code, re.I):
        issues.append("这份程序用于生成 ADRS。请放在申请人 SAS 源码栏，并另选汇总主要 ORR 结果的 SAS。")
    elif re.search(r"\b(?:ORR14|BESTOR14|Lugano\s+2014)\b", code, re.I) and not re.search(
        r"\b(?:ORR07|BESTOR07|Cheson\s+2007)\b", code, re.I
    ):
        issues.append("主程序只定位到 Lugano 2014。请提供 IRC Cheson 2007、FAS 的主要 ORR 分析程序。")
    elif not re.search(r"\b(?:ADRS|ORR(?:07)?|BESTOR07)\b|客观缓解", code, re.I):
        issues.append("未定位到 ADRS 或 ORR 主分析依据，请检查是否选错程序。其他终点请使用按主程序修改。")
    return issues


def study_orr_categories(source: str) -> dict[str, str]:
    """Preserve explicit IRC category filters without guessing missing fields."""
    code = _sas_without_comments(source)
    categories = {}
    for name in ("PARCAT1", "PARCAT2"):
        values = {value.strip() for _, value in re.findall(
            rf"""\b{name}\s*\)?\s*=\s*(['"])(.*?)\1""", code, re.I
        )}
        if len(values) > 1:
            raise ValueError(f"主程序对 {name} 使用多种取值，无法唯一确定主分析筛选条件。请按主程序修改并核对。")
        if not values:
            continue
        value = values.pop()
        if name == "PARCAT2" and value.casefold() != "cheson 2007":
            raise ValueError("主程序中的 PARCAT2 评估标准与 Cheson 2007 不一致，请核对主分析程序。")
        categories[name] = value
    return categories


def _infer_role(document: dict[str, Any]) -> str:
    role = document.get("role", "")
    if role in ALLOWED_ROLES:
        return role
    name = document.get("filename", "").lower()
    text = document.get("text", "")
    if document.get("kind") == "xml":
        if "sdtm" in name:
            return "sdtm_define"
        if "adam" in name or re.search(r"\b(?:ADSL|ADAE|ADLB|ADVS|ADTTE|ADEG)\b", text, re.I):
            return "adam_define"
        if re.search(r"\b(?:DM|AE|LB|VS|EG|EX|CM|MH|DS|SV)\b", text):
            return "sdtm_define"
        return "unknown_define"
    if document.get("kind") == "sas":
        return "applicant_sas"
    if document.get("kind") in {"docx", "pdf", "txt", "md"}:
        return "screened_rules"
    return "unknown"


def _has_embedded_clinical_rows(source: str) -> bool:
    """Reject inline observation data while allowing explicit code lookup tables.

    Some SAS programs use CARDS to declare small controlled code lists. These
    blocks are safe to inspect as source code when their INPUT statement names
    only non-subject, non-measurement fields and every row is symbolic text.
    Numeric values, dates, subject-like identifiers, unknown INPUT layouts, or
    malformed blocks remain blocked.
    """
    block_pattern = re.compile(
        r"(?ims)^\s*(cards|datalines)\s*;\s*\n(.*?)^\s*;\s*$"
    )
    sensitive_field = re.compile(
        r"(?:^|_)(?:USUBJID|SUBJID|SUBJECT|STUDYID|SITEID|AVAL|VALUE|RESULT|"
        r"DOSE|AMT|DATE|DT|DTC|ADTM|TRT|ARM|AGE|SEX|VISIT|SEQ)(?:$|_)",
        re.I,
    )
    for match in block_pattern.finditer(source):
        start = match.start()
        previous_data = max(source.rfind("data ", 0, start), source.rfind("DATA ", 0, start))
        preceding = source[previous_data:start] if previous_data >= 0 else source[:start]
        input_matches = list(re.finditer(r"(?im)^\s*input\s+([^;]+);", preceding))
        if not input_matches:
            return True
        input_fields = re.findall(
            r"[A-Za-z_][A-Za-z0-9_]*",
            re.sub(r"(?i)\b(?:input|informat|format|length)\b", "", input_matches[-1].group(1)),
        )
        # SAS modifiers such as $, ., and width values are filtered out by the
        # identifier expression above. Require at least two real fields.
        if len(input_fields) < 2 or any(sensitive_field.search(field) for field in input_fields):
            return True
        rows = [line.strip() for line in match.group(2).splitlines() if line.strip()]
        if not rows:
            return True
        for row in rows:
            fields = row.split()
            if len(fields) != len(input_fields):
                return True
            if any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,31}", value) for value in fields):
                return True
    # A CARDS/DATALINES declaration that did not match a complete terminated
    # block is ambiguous and should not be passed through for static review.
    declarations = list(re.finditer(r"(?im)^\s*(?:cards|datalines)\s*;", source))
    matched_starts = {m.start() for m in block_pattern.finditer(source)}
    if any(declaration.start() not in matched_starts for declaration in declarations):
        return True
    return False


def _validate_documents(documents: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    if not documents:
        raise ValueError("请先选择 define.xml、筛选后的规则摘录或申请人 SAS 源码")
    normalized: list[dict[str, Any]] = []
    notes: list[str] = []
    for document in documents:
        kind = document.get("kind", "")
        role = _infer_role(document)
        name = document.get("filename", "未命名材料")
        if kind not in ALLOWED_KINDS:
            raise ValueError(f"PoC 不接收临床数据文件或结果文件：{name}（仅接受 XML、SAS 源码和经筛选的文字材料）")
        if role not in ALLOWED_ROLES and role != "unknown_define":
            raise ValueError(f"请为材料指定用途：{name}")
        if role in {"sdtm_define", "adam_define", "unknown_define"} and kind != "xml":
            raise ValueError(f"数据定义材料必须为 XML：{name}")
        if role in {"applicant_sas", "main_analysis_sas"} and kind not in {"sas", "txt"}:
            raise ValueError(f"程序材料必须为 SAS 或保存为 TXT 的 SAS 源码：{name}")
        if role in {"screened_rules", "report_methods"} and kind not in {"docx", "pdf", "txt", "md"}:
            raise ValueError(f"规则或报告方法摘录应为 DOCX、PDF、TXT 或 MD：{name}")
        text = document.get("text", "")
        if role in {"applicant_sas", "main_analysis_sas"} and _has_embedded_clinical_rows(text):
            raise ValueError(f"{name} 含内嵌临床记录或无法确认类型的 CARDS/DATALINES 数据段；请移除记录后再进行源码审阅")
        normalized.append({**document, "role": role})
        if role == "unknown_define":
            notes.append(f"无法判断 {name} 是 SDTM 还是 ADaM define.xml；请在材料列表中明确指定角色。")
    return normalized, notes


def _rule_candidates(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    for document in documents:
        if document.get("role") not in {"screened_rules", "report_methods"}:
            continue
        current_pdf_page = None
        seen_rule_topics: set[tuple[str, str]] = set()
        lines = document.get("text", "").splitlines()
        line_index = 0
        while line_index < len(lines):
            line_no = line_index + 1
            line = lines[line_index]
            quote = line.strip()
            page_marker = re.fullmatch(r"\[PDF 第 (\d+) 页\]", quote)
            if page_marker:
                current_pdf_page = int(page_marker.group(1))
                line_index += 1
                continue
            # PDF text extraction often wraps one SAP bullet over several
            # physical lines. Keep the complete bullet as one searchable rule
            # candidate while retaining its starting page and line location.
            if document.get("kind") == "pdf" and re.match(r"^[•●▪◦]\s*", quote):
                quote = re.sub(r"^[•●▪◦]\s*", "", quote).strip()
                continuation_index = line_index + 1
                continuation_parts = [quote]
                while continuation_index < len(lines):
                    continuation = lines[continuation_index].strip()
                    if (
                        not continuation
                        or re.fullmatch(r"\[PDF 第 \d+ 页\]", continuation)
                        or re.match(r"^[•●▪◦]\s*", continuation)
                        or re.match(r"^\d+(?:\.\d+)+\.?\s+[A-Z]", continuation)
                    ):
                        break
                    continuation_parts.append(continuation)
                    continuation_index += 1
                quote = re.sub(r"\s+", " ", " ".join(continuation_parts)).strip()
                quote = re.sub(r"\s+([,.;:])", r"\1", quote)
                line_index = continuation_index
            else:
                line_index += 1
            if (
                not quote
                or len(quote) < 8
                or set(quote) <= set("-=*_ ")
                or re.search(r"confidential\s+page\s+\d+\s+of\s+\d+", quote, re.I)
                or quote.startswith("***")
            ):
                continue
            topics = [name for name, pattern in RULE_TOPIC_PATTERNS if re.search(pattern, quote, re.I)]
            # A new endpoint can have no disease-specific topic in our index.
            # Keep its explicit analysis instructions available for manual review.
            if not topics:
                if re.search(r"\bsensitivity (?:analyses|scenario|assessment)\b|敏感性(?:方案|检验|情景)", quote, re.I):
                    topics = ["敏感性分析"]
                elif re.search(r"\b(?:primary|main) (?:analys(?:is|es)|estimand|efficacy endpoint)\b|主要?分析|主估计目标", quote, re.I):
                    topics = ["主要分析"]
                elif re.search(r"\b(?:alternative|alternate|additional) (?:analysis|scenario)\b|替代(?:方案|分析)|补充分析", quote, re.I):
                    topics = ["其他分析依据"]
            if (
                document.get("kind") == "pdf"
                and quote.casefold().startswith("orr evaluated by irc")
                and "same methods as described in section 5.2.8.1" in quote.casefold()
                and ("fas" in quote.casefold() or "irc efficacy evaluable set" in quote.casefold())
            ):
                # A complete ORR sensitivity bullet can match several broad
                # topic patterns. Keep one searchable row under its most
                # useful review topic instead of duplicating the same rule.
                topics = ["主要疗效与应答"]
            if not topics:
                continue
            normalized_quote = re.sub(r"\s+", " ", quote).casefold()
            if document.get("kind") == "pdf" and current_pdf_page:
                location = f"PDF 物理第 {current_pdf_page} 页"
            else:
                location = f"提取文本第 {line_no} 行"
            for topic in topics:
                key = (normalized_quote, topic)
                if key in seen_rule_topics:
                    continue
                seen_rule_topics.add(key)
                digest = _sha(document["filename"] + "\n" + str(line_no) + "\n" + topic + "\n" + quote)[:10].upper()
                rules.append({
                    "id": "RULE-" + digest,
                    "name": topic,
                    "text": quote,
                    "source": document["filename"],
                    "source_sha256": document.get("sha256", ""),
                    "location": location,
                    "status": "待审评员确认",
                    "confirmed": False,
                })
    return rules[:1000]


def _parse_sas_steps(source: str, filename: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    # Replace comments with spaces, preserving physical line locations.
    clean = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), source, flags=re.S)
    clean = re.sub(r"(?m)^\s*\*[^\n]*?;[^\n]*$", "", clean)
    statements: list[dict[str, Any]] = []
    buffer = ""
    start_line = 1
    line_no = 1
    quote = ""
    for char in clean:
        if not buffer.strip():
            start_line = line_no
        buffer += char
        if char in {"'", '"'}:
            if quote == char:
                quote = ""
            elif not quote:
                quote = char
        if char == ";" and not quote:
            value = buffer.strip()
            if value:
                statements.append({"text": value, "start_line": start_line, "end_line": line_no})
            buffer = ""
        if char == "\n":
            line_no += 1
    if buffer.strip():
        statements.append({"text": buffer.strip(), "start_line": start_line, "end_line": line_no})

    steps: list[dict[str, Any]] = []
    risks: list[dict[str, Any]] = []
    dependencies: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def flush() -> None:
        nonlocal current
        if not current:
            return
        joined = "\n".join(item["text"] for item in current["statements"])
        reads = set()
        writes = set()
        actions = []
        for item in current["statements"]:
            stmt = item["text"].strip()
            line = item["start_line"]
            for match in re.finditer(r"\b(?:set|merge)\s+([\w.]+(?:\s+[\w.]+)*)", stmt, re.I):
                reads.update(re.findall(r"[A-Za-z_][\w.]*", match.group(1)))
            if re.match(r"\s*data\b", stmt, re.I):
                writes.update(re.findall(r"[A-Za-z_][\w.]*", re.sub(r"(?is)^\s*data\s+", "", stmt.split(";", 1)[0])))
                actions.append({"line": line, "kind": "建立目标数据集", "text": stmt[:300]})
            elif re.match(r"\s*proc\s+sql\b", stmt, re.I):
                actions.append({"line": line, "kind": "SQL 计算/关联", "text": stmt[:300]})
            elif re.match(r"\s*proc\s+", stmt, re.I):
                actions.append({"line": line, "kind": "统计过程", "text": stmt[:300]})
            elif re.match(r"\s*(?:set|merge|from|join)\b", stmt, re.I):
                actions.append({"line": line, "kind": "读取/合并来源", "text": stmt[:300]})
            elif re.match(r"\s*(?:if|where|by|retain|array)\b", stmt, re.I):
                actions.append({"line": line, "kind": "筛选/排序/赋值条件", "text": stmt[:300]})
            elif re.search(r"\b(?:create\s+table|insert\s+into)\s+[\w.]+", stmt, re.I):
                actions.append({"line": line, "kind": "SQL 生成目标", "text": stmt[:300]})
            hardcode = re.search(r"\bif\b(.+?)\bthen\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([^;]+)", stmt, re.I)
            assignment = hardcode or re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([^;]+)", stmt, re.I)
            if assignment and current["kind"] == "DATA 步骤":
                if hardcode:
                    condition, lhs, rhs = hardcode.group(1), hardcode.group(2), hardcode.group(3).strip()
                else:
                    condition, lhs, rhs = "", assignment.group(1), assignment.group(2).strip()
                constant = bool(re.fullmatch(r"(?:[-+]?\d+(?:\.\d+)?|\.[A-Za-z_]+\.|['\"][^'\"]*['\"])", rhs))
                condition_identifiers = {name.upper() for name in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", condition)}
                subject_specific = bool(re.search(
                    r"\b(?:USUBJID|SUBJID|SUBJECT|OBS[I]?D|SPID)\b\s*=\s*(['\"])(?!\1\s*\1)[^'\"]+\1",
                    condition,
                    re.I,
                ))
                targeted_constant = constant and bool(hardcode) and (
                    subject_specific
                    or lhs.upper() in HIGH_IMPACT_ASSIGNMENTS
                    or lhs.upper() in condition_identifiers
                )
                if targeted_constant:
                    risks.append({
                        "severity": "待核风险",
                        "title": "关键变量或特定记录的条件赋值需核对依据",
                        "file": filename,
                        "line": line,
                        "variable": lhs,
                        "condition": stmt[:300],
                        "detail": "这是程序审阅线索，不代表错误；请核对规则依据、受影响记录范围及对分析结果的影响。",
                    })
                actions.append({"line": line, "kind": "变量赋值/衍生", "text": stmt[:300], "target": lhs})
            chained_comparison = re.search(
                r"(?<![<>=])(?:[A-Za-z_][A-Za-z0-9_.]*|\.|[-+]?\d+(?:\.\d+)?|['\"][^'\"]*['\"])"
                r"\s*(?:<=|>=|<|>)\s*"
                r"(?:[A-Za-z_][A-Za-z0-9_.]*|\.|[-+]?\d+(?:\.\d+)?|['\"][^'\"]*['\"])"
                r"\s*(?:<=|>=|<|>)\s*"
                r"(?:[A-Za-z_][A-Za-z0-9_.]*|\.|[-+]?\d+(?:\.\d+)?|['\"][^'\"]*['\"])",
                stmt,
            )
            if chained_comparison:
                risks.append({
                    "severity": "高优先级待核",
                    "title": "连续比较表达式需核实 SAS 逻辑",
                    "file": filename,
                    "line": line,
                    "variable": "",
                    "condition": chained_comparison.group(0)[:300],
                    "detail": "SAS 会按顺序计算比较结果。若本意是判断变量是否落在区间内，应核对是否需要分别比较并用 AND 连接，例如 low <= value and value <= high。当前只提示核查，尚未认定结果受影响。",
                })
        for match in re.finditer(r"%include\s+['\"]?([^;'\"]+)['\"]?|%([A-Za-z_]\w*)\s*\(", joined, re.I):
            dependencies.append({"file": filename, "line": current["start_line"], "reference": match.group(0)[:200], "status": "需提供定义或保留待核"})
        steps.append({
            "id": f"{filename}:{len(steps) + 1}",
            "file": filename,
            "kind": current["kind"],
            "line_start": current["start_line"],
            "line_end": current["end_line"],
            "reads": sorted(reads),
            "writes": sorted(writes),
            "actions": actions,
            "source": joined[:4000],
            "status": "静态解析候选，待审阅",
        })
        current = None

    for item in statements:
        text = item["text"].strip()
        start = re.match(r"^(data|proc)\s+([A-Za-z_][\w.]*)", text, re.I)
        if start:
            flush()
            kind = "DATA 步骤" if start.group(1).lower() == "data" else f"PROC {start.group(2).upper()}"
            current = {"kind": kind, "start_line": item["start_line"], "end_line": item["end_line"], "statements": []}
        if current:
            current["statements"].append(item)
            current["end_line"] = item["end_line"]
            if re.match(r"^(run|quit)\s*;?$", text, re.I):
                flush()
        else:
            # Macro setup and standalone metadata are retained as visible steps.
            if text and not re.match(r"^%?(?:let|put)\b", text, re.I):
                current = {"kind": "独立语句", "start_line": item["start_line"], "end_line": item["end_line"], "statements": [item]}
                flush()
            macro = re.search(r"%include\s+['\"]?([^;'\"]+)['\"]?|%([A-Za-z_]\w*)\s*\(", text, re.I)
            if macro:
                dependencies.append({"file": filename, "line": item["start_line"], "reference": macro.group(0)[:200], "status": "需提供定义或保留待核"})
    flush()
    # De-duplicate dependency references collected both from a step and standalone scan.
    unique_dependencies = {(x["file"], x["line"], x["reference"]): x for x in dependencies}
    return steps, risks, list(unique_dependencies.values())


def _metadata_bundle(documents: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    definitions = {"sdtm": [], "adam": [], "unknown": []}
    notes: list[str] = []
    for document in documents:
        if document.get("kind") != "xml":
            continue
        role = document.get("role", "")
        if role not in {"sdtm_define", "adam_define", "unknown_define"}:
            continue
        try:
            parsed = parse_define_xml(document["text"], role=role, filename=document["filename"])
        except Exception as exc:
            notes.append(f"{document['filename']} 解析失败：{type(exc).__name__}: {exc}")
            continue
        material_id = document.get("sha256", _sha(document["text"]))[:12]
        parsed["material_id"] = material_id
        parsed["material_version"] = f"{document['filename']} · SHA-256 {material_id}"
        for variable in parsed["variables"]:
            variable["material_id"] = material_id
            variable["material_version"] = parsed["material_version"]
        key = {"sdtm_define": "sdtm", "adam_define": "adam"}.get(role, "unknown")
        definitions[key].append(parsed)
        if key == "unknown":
            notes.append(f"{document['filename']} 尚未确认属于 SDTM 还是 ADaM define.xml。")
    return definitions, notes


def _lineage(definitions: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    source_vars = [v for d in definitions["sdtm"] for v in d["variables"]]
    target_vars = [v for d in definitions["adam"] for v in d["variables"]]
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    source_index: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    target_index: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for variable in source_vars:
        source_index[(variable["dataset"].upper(), variable["variable"].upper())].append(variable)
    for variable in target_vars:
        target_index[(variable["dataset"].upper(), variable["variable"].upper())].append(variable)
    for variable in source_vars + target_vars:
        role = variable.get("define_role", "unknown")
        prefix = "SDTM" if role == "sdtm_define" else "ADaM" if role == "adam_define" else "待分类"
        version_tag = f"@{variable.get('material_id', 'unknown')}" if variable.get("material_id") else ""
        node_id = f"{prefix}{version_tag}.{variable['dataset']}.{variable['variable']}"
        nodes.append({
            "id": node_id,
            "label": f"{variable['dataset']}.{variable['variable']}",
            "dataset": variable["dataset"],
            "variable": variable["variable"],
            "kind": prefix,
            "label_text": variable.get("label", ""),
            "type": variable.get("type", ""),
            "source_file": variable.get("source_file", ""),
            "material_id": variable.get("material_id", ""),
            "material_version": variable.get("material_version", ""),
            "origin_text": variable.get("origin_text", ""),
        })
    for target in target_vars:
        target_id = f"ADaM@{target.get('material_id', 'unknown')}.{target['dataset']}.{target['variable']}"
        candidates: list[tuple[str, str, str]] = []
        ambiguous_candidate = False
        for origin in target.get("origin_records", []):
            if origin.get("source_dataset") and origin.get("source_variable"):
                candidates.append((origin["source_dataset"], origin["source_variable"], origin.get("description") or origin.get("method") or origin.get("type", "源变量引用")))
            else:
                # Cross-file predecessor OIDs often preserve the source dataset
                # and variable suffix even when the source XML is separate.
                group_token = origin.get("source_group_oid", "").split(".")[-1].upper()
                item_token = origin.get("source_item_oid", "").split(".")[-1].upper()
                if (group_token, item_token) in source_index:
                    candidates.append((group_token, item_token, f"define.xml 前驱引用：{origin.get('source_group_oid')} / {origin.get('source_item_oid')}"))
        for ref in target.get("explicit_source_refs", []):
            candidates.append((ref["dataset"], ref["variable"], f"define.xml 原文引用：{ref['basis']}"))
        matched = set()
        for dataset, variable, evidence in candidates:
            key = (dataset.upper(), variable.upper())
            source_matches = source_index.get(key, []) + target_index.get(key, [])
            if len(source_matches) > 1:
                ambiguous_candidate = True
                continue
            if not source_matches:
                continue
            source = source_matches[0]
            source_role = source.get("define_role", "")
            source_prefix = "SDTM" if source_role == "sdtm_define" else "ADaM"
            source_id = f"{source_prefix}@{source.get('material_id', 'unknown')}.{source['dataset']}.{source['variable']}"
            target_id = f"ADaM@{target.get('material_id', 'unknown')}.{target['dataset']}.{target['variable']}"
            edge_key = (source_id, target_id)
            if edge_key in matched:
                continue
            matched.add(edge_key)
            edges.append({
                "from": source_id,
                "to": target_id,
                "status": "define.xml 明示来源",
                "evidence": evidence or "define.xml 中的来源引用",
                "source_file": target.get("source_file", ""),
                "source_material_version": source.get("material_version", ""),
                "target_material_version": target.get("material_version", ""),
            })
        if not matched:
            unresolved.append({
                "target": target_id,
                "source_file": target.get("source_file", ""),
                "origin_text": target.get("origin_text", ""),
                "status": "存在多份同名 SDTM/ADaM 定义，来源版本待选择" if ambiguous_candidate else "缺少可定位的 SDTM/ADaM 来源关系，待核",
            })
    return {
        "nodes": nodes,
        "edges": edges,
        "unresolved": unresolved,
        "note": "关系图只展示 define.xml 明确说明的元数据来源；线条宽度不代表受试者人数或结果数量。SAS 源码中的推断依赖单独展示。",
    }


def _match_rules_to_steps(rules: list[dict[str, Any]], steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    findings = []
    for rule in rules:
        quote = rule["text"]
        identifiers = {x.upper() for x in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{1,31}\b", quote)}
        keywords = [term for term in RULE_TERMS if term.casefold() in quote.casefold()]
        matches = []
        for step in steps:
            searchable = (step["source"] + " " + " ".join(step["reads"] + step["writes"])).upper()
            if identifiers.intersection(set(re.findall(r"\b[A-Z_][A-Z0-9_]{1,31}\b", searchable))):
                matches.append(step)
            elif keywords and any(term.casefold() in step["source"].casefold() for term in keywords):
                matches.append(step)
        findings.append({
            "rule_id": rule["id"],
            "rule_name": rule["name"],
            "rule_source": rule["source"],
            "rule_location": rule["location"],
            "rule_text": quote,
            "code_locations": [f"{s['file']} L{s['line_start']}-L{s['line_end']}" for s in matches],
            "status": "找到可能相关代码，需审评员逐项比对" if matches else "未定位到对应代码；不能据此判错，需人工核查",
            "comparison_type": "静态候选关联，不自动判定一致或错误",
        })
    return findings


def analyze_sdtm_review(documents: list[dict[str, Any]]) -> dict[str, Any]:
    documents, role_notes = _validate_documents(documents)
    definitions, parse_notes = _metadata_bundle(documents)
    rules = _rule_candidates(documents)
    source_programs = [d for d in documents if d.get("role") in {"applicant_sas", "main_analysis_sas"}]
    steps: list[dict[str, Any]] = []
    risks: list[dict[str, Any]] = []
    dependencies: list[dict[str, Any]] = []
    for doc in source_programs:
        parsed_steps, parsed_risks, parsed_deps = _parse_sas_steps(doc["text"], doc["filename"])
        steps.extend(parsed_steps)
        risks.extend(parsed_risks)
        dependencies.extend(parsed_deps)
    graph = _lineage(definitions)
    comparisons = _match_rules_to_steps(rules, steps)
    blockers = []
    if not definitions["sdtm"] and not definitions["adam"]:
        blockers.append("未解析到 SDTM 或 ADaM define.xml；阶段一无法建立变量关系。")
    if not rules:
        blockers.append("尚未提供经审评筛选的规则/报告方法摘录；程序与规则比对及后续源码编制待补。")
    if not source_programs:
        blockers.append("尚未提供申请人 SAS 源码；程序解读和 SAP 对照不能开始。")
    if definitions["unknown"]:
        blockers.append("有 define.xml 文件角色未确认；请明确它属于 SDTM 还是 ADaM。")
    if any("存在多份同名" in item["status"] for item in graph["unresolved"]):
        blockers.append("同名 SDTM/ADaM 变量出现在多个材料版本中；请先选定适用版本，避免跨版本建立来源关系。")
    tool_trace = [
        {
            "order": 1,
            "tool": "材料角色与格式检查",
            "status": "已完成",
            "result": f"检查 {len(documents)} 份材料；临床数据文件与含内嵌记录的 SAS 文件会被拒绝。",
        },
        {
            "order": 2,
            "tool": "define.xml 元数据解析",
            "status": "已完成" if definitions["sdtm"] or definitions["adam"] else "待补材料",
            "result": f"识别 {len(definitions['sdtm'])} 份 SDTM、{len(definitions['adam'])} 份 ADaM define.xml，共 {sum(d['variable_count'] for group in definitions.values() for d in group)} 个变量。",
        },
        {
            "order": 3,
            "tool": "规则原文摘录",
            "status": "待人工确认" if rules else "待补材料",
            "result": f"形成 {len(rules)} 条规则候选；均未自动批准。",
        },
        {
            "order": 4,
            "tool": "申请人 SAS 步骤与风险扫描",
            "status": "已完成" if source_programs else "待补材料",
            "result": f"解析 {len(steps)} 个代码步骤，形成 {len(risks)} 条静态风险提示，发现 {len(dependencies)} 项待核依赖。",
        },
        {
            "order": 5,
            "tool": "define.xml 来源关系整理",
            "status": "已完成" if graph["edges"] else "部分完成 / 有待核关系",
            "result": f"展示 {len(graph['edges'])} 条明示来源关系，另有 {len(graph['unresolved'])} 个目标变量待核；不按同名自动连线。",
        },
        {
            "order": 6,
            "tool": "规则与 SAS 代码位置关联",
            "status": "已完成" if comparisons else "待补规则或源码",
            "result": f"形成 {len(comparisons)} 条静态关联线索；是否符合规则由审评员判断。",
        },
        {
            "order": 7,
            "tool": "阶段放行检查",
            "status": "待补材料" if blockers else "待审评员确认",
            "result": "；".join(blockers) if blockers else "材料解析完成；规则、映射与程序差异仍需审评员确认。",
        },
    ]
    return {
        "workflow": "SDTM→ADaM 四阶段复核",
        "mode": "本地元数据与源码静态处理；不读取临床记录、不调用模型、不执行 SAS",
        "agent": {
            "name": "SDTM→ADaM 受控流程编排 Agent",
            "mode": "按固定步骤调用本地解析、扫描与关联工具；当前不调用大模型",
            "human_approval_required": True,
            "can_auto_approve_rules": False,
        },
        "tool_trace": tool_trace,
        "materials": [{"filename": d["filename"], "kind": d["kind"], "role": d["role"], "sha256": d.get("sha256", ""), "characters": len(d["text"])} for d in documents],
        "metadata": {
            "sdtm": [{"filename": d["filename"], "material_id": d.get("material_id", ""), "material_version": d.get("material_version", ""), "dataset_count": len(d["datasets"]), "variable_count": d["variable_count"], "datasets": d["datasets"]} for d in definitions["sdtm"]],
            "adam": [{"filename": d["filename"], "material_id": d.get("material_id", ""), "material_version": d.get("material_version", ""), "dataset_count": len(d["datasets"]), "variable_count": d["variable_count"], "datasets": d["datasets"]} for d in definitions["adam"]],
            "unknown": [{"filename": d["filename"], "dataset_count": len(d["datasets"]), "variable_count": d["variable_count"], "datasets": d["datasets"]} for d in definitions["unknown"]],
            "variable_count": sum(d["variable_count"] for group in definitions.values() for d in group),
        },
        "rules": rules,
        "lineage": graph,
        "applicant_program": {"steps": steps, "risks": risks, "dependencies": dependencies},
        "rule_comparisons": comparisons,
        "notes": role_notes + parse_notes,
        "blockers": blockers,
        "stages": [
            {"id": 1, "name": "资料解析", "status": "可查看" if definitions["sdtm"] or definitions["adam"] else "待补资料", "output": "数据关系动态桑基图"},
            {"id": 2, "name": "规则与程序核验", "status": "可查看" if rules and source_programs else "待补资料", "output": "申请人程序解读与 SAP 比对"},
            {"id": 3, "name": "复核程序编制", "status": "待规则与映射确认", "output": "复核衍生和分析 SAS 程序"},
            {"id": 4, "name": "敏感性程序", "status": "待主要程序及明确调整依据", "output": "敏感性分析 SAS 程序"},
        ],
        "deliverables": [
            {"id": 1, "name": "复核衍生和分析程序", "status": "待阶段三生成", "detail": "从 SDTM 编写候选 SAS；按确认规则和映射生成，静态检查后仍需人工审查和中心执行。"},
            {"id": 2, "name": "数据关系动态桑基图", "status": "已形成元数据关系候选" if graph["nodes"] else "待解析", "detail": graph["note"]},
            {"id": 3, "name": "敏感性分析程序", "status": "待有明确调整依据后生成", "detail": "沿用主要结果程序；未由已筛选材料明确的属性或改法保持待核。"},
            {"id": 4, "name": "申请人程序解读与 SAP 比对", "status": "已形成静态候选" if comparisons else "待补规则或源码", "detail": "逐条展示原文与可定位代码；静态候选关联不等同于规则一致性结论。"},
        ],
        "safety": "本流程不接受 CSV/临床数据集，不连接数据环境；只处理元数据、筛选后的规则文字及 SAS 源码。请勿上传含临床记录的代码片段。",
    }


def _checked_mappings(payload: dict[str, Any], analysis: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    rules = {r["id"]: r for r in analysis["rules"]}
    approved = set(payload.get("confirmed_rule_ids", []))
    errors = []
    if not approved or not approved.issubset(rules.keys()):
        errors.append("请只确认当前已导入的规则候选，并至少确认一条规则。")
    source_nodes = [node for node in analysis["lineage"]["nodes"] if node["kind"] == "SDTM"]
    target_nodes = [node for node in analysis["lineage"]["nodes"] if node["kind"] == "ADaM"]
    source_counts: dict[tuple[str, str], int] = defaultdict(int)
    target_counts: dict[tuple[str, str], int] = defaultdict(int)
    for node in source_nodes:
        source_counts[(node["dataset"].upper(), node["variable"].upper())] += 1
    for node in target_nodes:
        target_counts[(node["dataset"].upper(), node["variable"].upper())] += 1
    source_vars = {
        (node["dataset"].upper(), node["variable"].upper())
        for node in source_nodes
    }
    target_vars = {
        (node["dataset"].upper(), node["variable"].upper())
        for node in target_nodes
    }
    explicit_lineage_pairs = set()
    for edge in analysis["lineage"].get("edges", []):
        source_parts = edge.get("from", "").rsplit(".", 2)
        target_parts = edge.get("to", "").rsplit(".", 2)
        if (
            len(source_parts) == 3
            and len(target_parts) == 3
            and source_parts[0].startswith("SDTM@")
            and target_parts[0].startswith("ADaM@")
            and edge.get("status") == "define.xml 明示来源"
        ):
            explicit_lineage_pairs.add((
                source_parts[-2].upper(),
                source_parts[-1].upper(),
                target_parts[-2].upper(),
                target_parts[-1].upper(),
            ))
    mappings = payload.get("mappings", [])
    if not isinstance(mappings, list) or not mappings:
        errors.append("至少需要一条审评员确认的数据集/变量对应关系。")
        return [], errors
    checked = []
    for index, row in enumerate(mappings, 1):
        if not isinstance(row, dict):
            errors.append(f"第 {index} 条映射格式无效。")
            continue
        source_ds = str(row.get("source_dataset", "")).strip()
        source_var = str(row.get("source_variable", "")).strip()
        target_ds = str(row.get("target_dataset", "")).strip()
        target_var = str(row.get("target_variable", "")).strip()
        rule_ids = row.get("rule_ids", [])
        if not all(SAS_NAME.fullmatch(value) for value in [source_ds, source_var, target_ds, target_var]):
            errors.append(f"第 {index} 条映射的数据集/变量名称无效。")
            continue
        if (source_ds.upper(), source_var.upper()) not in source_vars:
            errors.append(f"第 {index} 条映射来源 {source_ds}.{source_var} 未见于已上传的 SDTM define.xml。")
            continue
        if source_counts[(source_ds.upper(), source_var.upper())] > 1:
            errors.append(f"第 {index} 条映射来源 {source_ds}.{source_var} 在多份 SDTM define.xml 中重复；请先确定材料版本并只保留适用版本。")
            continue
        if target_vars and (target_ds.upper(), target_var.upper()) not in target_vars:
            errors.append(f"第 {index} 条映射目标 {target_ds}.{target_var} 未见于已上传的 ADaM define.xml。")
            continue
        if target_counts[(target_ds.upper(), target_var.upper())] > 1:
            errors.append(f"第 {index} 条映射目标 {target_ds}.{target_var} 在多份 ADaM define.xml 中重复；请先确定材料版本并只保留适用版本。")
            continue
        expression = str(row.get("expression", "")).strip() or source_var
        rule_ids_are_confirmed = isinstance(rule_ids, list) and all(rid in approved for rid in rule_ids)
        has_explicit_direct_origin = (
            (source_ds.upper(), source_var.upper(), target_ds.upper(), target_var.upper()) in explicit_lineage_pairs
            and expression.upper() == source_var.upper()
        )
        if not rule_ids_are_confirmed or (not rule_ids and not has_explicit_direct_origin):
            errors.append(
                f"第 {index} 条映射需关联已确认规则；仅当 define.xml 明示该来源关系且表达式为来源变量直接传递时，可不关联 SAP 规则。"
            )
            continue
        if len(expression) > 300 or re.search(r"[;\n\r%&]|/\*|\*/", expression):
            errors.append(f"第 {index} 条映射表达式含不允许的代码控制字符。")
            continue
        if not re.fullmatch(r"[A-Za-z0-9_.'" + '"' + r"()+*/<>=!,: -]+", expression):
            errors.append(f"第 {index} 条映射表达式含未支持字符；请保留在待核状态。")
            continue
        checked.append({
            "source_dataset": source_ds,
            "source_variable": source_var,
            "target_dataset": target_ds,
            "target_variable": target_var,
            "expression": expression,
            "rule_ids": rule_ids,
            "mapping_basis": "define.xml 明示来源，直接传递" if has_explicit_direct_origin and not rule_ids else "已确认 SAP 规则",
        })
    return checked, errors


def _render_sas(
    mappings: list[dict[str, Any]],
    source_files: list[str],
    mode: str = "primary",
    sensitivity: dict[str, Any] | None = None,
    include_analysis_placeholder: bool = True,
) -> tuple[str, list[str]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in mappings:
        grouped[row["target_dataset"]].append(row)
    source_by_target: dict[str, set[str]] = {target: {row["source_dataset"] for row in rows} for target, rows in grouped.items()}
    issues = []
    multiple_source_targets = [target for target, sources in source_by_target.items() if len(sources) > 1]
    if multiple_source_targets:
        issues.append("多个 SDTM 来源域需合并到同一 ADaM 数据集；连接键、记录粒度和一对多关系未确认，程序保留待补代码，不作为可运行成品。")
    lines = [
        "/*",
        " * SDTM -> ADaM review program | CANDIDATE / STATIC REVIEW ONLY",
        f" * Variant: {mode}",
        " * No clinical records were uploaded; this program was not executed.",
        " * No external macro dependency is generated by this template.",
    ]
    if sensitivity:
        lines.extend([
            f" * Sensitivity basis rule: {sensitivity['rule_id']}",
            f" * Changed target: {sensitivity['target_variable']}",
            f" * Change rationale: {sensitivity['change_reason']}",
        ])
    lines.extend([" */", 'libname sdtm "/CHANGE/TO/APPROVED/SDTM/PATH";', 'libname adam "/CHANGE/TO/APPROVED/ADAM/PATH";', ""])
    for target, rows in grouped.items():
        sources = sorted({row["source_dataset"] for row in rows})
        if len(sources) > 1:
            lines.append(f"/* INCOMPLETE: target {target} needs a reviewed join across {', '.join(sources)}. */")
            for source in sources:
                lines.extend([f"data work._{target.lower()}_{source.lower()};", f"  set sdtm.{source};", "run;", ""])
            lines.append(f"/* TODO: define and verify keys/cardinality before creating adam.{target}. */")
            continue
        source = sources[0]
        lines.extend([f"/* Inputs: {', '.join(source_files)} */", f"data adam.{target};", f"  set sdtm.{source};"])
        for row in rows:
            expression = row["expression"]
            if sensitivity and row["target_variable"] == sensitivity["target_variable"]:
                expression = sensitivity["adjusted_expression"]
            if row["rule_ids"]:
                evidence_comment = f"Rules: {', '.join(row['rule_ids'])}"
            else:
                evidence_comment = "Source: define.xml explicit origin, direct transfer"
            lines.append(f"  {row['target_variable']} = {expression}; /* {evidence_comment} */")
        keep = " ".join(dict.fromkeys(row["target_variable"] for row in rows))
        lines.extend([f"  keep {keep};", "run;", ""])
    if not grouped:
        lines.append("/* TODO: no confirmed source-to-target variable mappings were provided. */")
    if include_analysis_placeholder:
        lines.extend([
            "/* TODO: Add the SAP-specified primary statistical analysis statements.",
            "   The supplied materials do not define a supported analysis method here;",
            "   no model, endpoint, missing-data method, or result format was inferred. */",
        ])
    return "\n".join(lines).rstrip() + "\n", issues


def _analysis_program(
    payload: dict[str, Any],
    mappings: list[dict[str, Any]],
    available_rules: list[dict[str, Any]],
) -> tuple[str, list[str]]:
    task = payload.get("analysis_task")
    if not task:
        return "", []
    if task not in TASKS:
        raise ValueError("未知的分析任务")
    if task in {"continuous", "binary", "km"} and payload.get("analysis_scope_confirmed") is not True:
        raise ValueError("请确认源数据已按 SAP 限定到目标参数/访视及每位受试者一条分析记录")
    analysis_rules = payload.get("analysis_rule_ids", [])
    confirmed_rules = set(payload.get("confirmed_rule_ids", []))
    if not isinstance(analysis_rules, list) or not analysis_rules or not set(analysis_rules).issubset(confirmed_rules):
        raise ValueError("请选择本任务使用的已确认分析规则")
    _validate_analysis_rules(task, analysis_rules, confirmed_rules, available_rules)

    produced: dict[str, set[str]] = defaultdict(set)
    for row in mappings:
        produced[row["target_dataset"].upper()].add(row["target_variable"].upper())
    target_datasets = set(produced)
    analysis_mapping = payload.get("analysis_mapping", {})
    if not isinstance(analysis_mapping, dict):
        raise ValueError("分析变量映射格式无效")

    if task == "teae":
        safety_dataset = str(analysis_mapping.get("safety_dataset", "")).strip()
        event_dataset = str(analysis_mapping.get("event_dataset", "")).strip()
        if safety_dataset.upper() == event_dataset.upper():
            raise ValueError("TEAE 安全人群分母与不良事件必须来自不同的 ADaM 数据集")
        if safety_dataset.upper() not in target_datasets or event_dataset.upper() not in target_datasets:
            raise ValueError("TEAE 复核需要分别生成安全人群和事件数据集，并明确指定两者")
        requirements = {
            "population_flag": safety_dataset,
            "treatment": safety_dataset,
            "subject": safety_dataset,
            "treatment_emergent": event_dataset,
            "soc": event_dataset,
            "pt": event_dataset,
        }
        missing = [f"{dataset}.{analysis_mapping.get(field, '')}" for field, dataset in requirements.items()
                   if str(analysis_mapping.get(field, "")).upper() not in produced[dataset.upper()]]
        if missing:
            raise ValueError("TEAE 分析变量必须已由确认映射生成：" + "、".join(missing))
        code = generate_teae_incidence_sas(
            safety_dataset,
            event_dataset,
            analysis_mapping,
            rule_confirmed=True,
        )
        code = "\n".join(f"/* Rules: {rule_id} */" for rule_id in analysis_rules) + "\n" + code
        return code, ["TEAE 候选已从独立安全人群来源计算 N，并区分 n、e 和百分比；零事件 SOC/PT 表壳、严重程度/相关性分层仍需按 SAP 补充。"]

    dataset = str(analysis_mapping.get("dataset", "")).strip()
    if dataset.upper() not in target_datasets:
        raise ValueError("分析数据集必须是本次已映射生成的 ADaM 数据集")
    required_fields = {
        "baseline": ["population_flag", "treatment", "subject", "age", "sex"],
        "continuous": ["population_flag", "treatment", "subject", "change", "baseline"],
        "binary": ["population_flag", "treatment", "subject", "response"],
        "km": ["population_flag", "treatment", "subject", "time", "event"],
    }[task]
    missing = [key for key in required_fields if not str(analysis_mapping.get(key, "")).strip()]
    if missing:
        raise ValueError("分析字段映射未完成：" + "、".join(missing))
    unmapped = [key for key in required_fields if str(analysis_mapping[key]).upper() not in produced[dataset.upper()]]
    if unmapped:
        raise ValueError("分析字段尚未由 SDTM→ADaM 映射生成：" + "、".join(f"{key}={analysis_mapping[key]}" for key in unmapped))
    selected_rule_text = "\n".join(
        rule.get("text", "") for rule in available_rules
        if rule.get("id") in analysis_rules
    )
    exact_orr_match = re.search(r"\bClopper\s*[-–]?\s*Pearson\b", selected_rule_text, re.I)
    response_value_match = re.search(r"\bRESP\s*=\s*(\d+)\b", selected_rule_text, re.I)
    if task == "binary" and exact_orr_match and response_value_match:
        if str(analysis_mapping.get("response", "")).upper() != "RESP":
            raise ValueError("所选 SAP 规则明确规定 RESP 应答编码，请将应答变量映射到 RESP")
        code = generate_orr_sas(
            dataset,
            analysis_mapping,
            response_value_match.group(1),
            rule_confirmed=True,
        )
    else:
        code = generate_sas(task, dataset, analysis_mapping, rule_confirmed=True)
    code = "\n".join(f"/* Rules: {rule_id} */" for rule_id in analysis_rules) + "\n" + code
    return code, []


def _validate_analysis_rules(
    task: str,
    analysis_rule_ids: list[str],
    confirmed_rule_ids: set[str],
    available_rules: list[dict[str, Any]],
) -> None:
    if not isinstance(analysis_rule_ids, list) or not analysis_rule_ids or not set(analysis_rule_ids).issubset(confirmed_rule_ids):
        raise ValueError("请选择本任务使用的已确认分析规则")
    required_rule_topics = {
        # The baseline template currently summarizes ADSL age and sex.
        # Visit-based baseline selection is for separate assessment tasks.
        "baseline": {"分析集", "人口学变量定义"},
        "teae": {"分析集", "安全性与不良事件"},
        "continuous": {"分析集", "基线与访视", "主要疗效与应答", "缺失日期与缺失值"},
        "binary": {"分析集", "主要疗效与应答", "缺失日期与缺失值"},
        "km": {"分析集", "生存终点与删失", "缺失日期与缺失值"},
    }[task]
    selected_topics = {
        rule.get("name", "") for rule in available_rules
        if rule.get("id") in analysis_rule_ids
    }
    missing_topics = sorted(required_rule_topics - selected_topics)
    if missing_topics:
        raise ValueError("所选并确认的 SAP 规则未覆盖本任务所需主题：" + "、".join(missing_topics))


def generate_existing_adam_analysis_program(
    documents: list[dict[str, Any]],
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Generate a statistical review candidate that reads an existing ADaM set.

    This mode intentionally does not claim to derive ADaM variables from SDTM.
    It validates the analysis fields against the uploaded ADaM define.xml, then
    generates the supported analysis template against the configured ADaM data.
    """
    documents, role_notes = _validate_documents(documents)
    analysis = analyze_sdtm_review(documents)
    task = payload.get("analysis_task")
    if task not in TASKS:
        raise ValueError("请选择有效的分析任务")
    analysis_rule_ids = payload.get("analysis_rule_ids", [])
    confirmed_rule_ids = set(payload.get("confirmed_rule_ids", []))
    _validate_analysis_rules(task, analysis_rule_ids, confirmed_rule_ids, analysis["rules"])

    definitions, _ = _metadata_bundle(documents)
    dataset_definitions: dict[str, list[set[str]]] = defaultdict(list)
    for define_file in definitions["adam"]:
        fields_by_dataset: dict[str, set[str]] = defaultdict(set)
        for variable in define_file["variables"]:
            fields_by_dataset[str(variable.get("dataset", "")).upper()].add(
                str(variable.get("variable", "")).upper()
            )
        for dataset_name, variables in fields_by_dataset.items():
            if dataset_name:
                dataset_definitions[dataset_name].append(variables)
    if not dataset_definitions:
        raise ValueError("使用现有 ADaM 分析需要上传并解析 ADaM define.xml")
    analysis_mapping = payload.get("analysis_mapping", {})
    if not isinstance(analysis_mapping, dict):
        raise ValueError("分析变量映射格式无效")

    required_fields = {
        "baseline": ["population_flag", "treatment", "subject", "age", "sex"],
        "continuous": ["population_flag", "treatment", "subject", "change", "baseline"],
        "binary": ["population_flag", "treatment", "subject", "response"],
        "km": ["population_flag", "treatment", "subject", "time", "event"],
        "teae": ["population_flag", "treatment", "subject", "treatment_emergent", "soc", "pt"],
    }[task]
    missing_fields = [field for field in required_fields if not str(analysis_mapping.get(field, "")).strip()]
    if missing_fields:
        raise ValueError("分析字段映射未完成：" + "、".join(missing_fields))

    dataset_field_map = {
        "baseline": {"dataset": required_fields},
        "continuous": {"dataset": required_fields},
        "binary": {"dataset": required_fields},
        "km": {"dataset": required_fields},
        "teae": {
            "safety_dataset": ["population_flag", "treatment", "subject"],
            "event_dataset": ["treatment_emergent", "soc", "pt"],
        },
    }[task]
    for dataset_key, fields in dataset_field_map.items():
        dataset_name = str(analysis_mapping.get(dataset_key, "")).strip()
        if not dataset_name:
            raise ValueError("请选择分析使用的 ADaM 数据集")
        matching_definitions = dataset_definitions.get(dataset_name.upper(), [])
        if not matching_definitions:
            raise ValueError(f"数据集 {dataset_name} 未在上传的 ADaM define.xml 中找到")
        if len(matching_definitions) > 1:
            raise ValueError(f"存在多个同名 {dataset_name} 定义，请只上传本次研究适用版本")
        variable_names = matching_definitions[0]
        missing_variables = [
            f"{field}={analysis_mapping.get(field, '')}"
            for field in fields
            if str(analysis_mapping.get(field, "")).upper() not in variable_names
        ]
        if missing_variables:
            raise ValueError(f"所选 ADaM 数据集 {dataset_name} 未定义这些分析字段：" + "、".join(missing_variables))

    if task == "teae":
        if str(analysis_mapping["safety_dataset"]).upper() == str(analysis_mapping["event_dataset"]).upper():
            raise ValueError("TEAE 安全人群分母与不良事件必须来自不同的 ADaM 数据集")
        if analysis_mapping.get("safety_dataset") and analysis_mapping.get("event_dataset"):
            synthetic_mappings = [
                {"target_dataset": analysis_mapping["safety_dataset"], "target_variable": analysis_mapping[field]}
                for field in ["population_flag", "treatment", "subject"]
            ] + [
                {"target_dataset": analysis_mapping["event_dataset"], "target_variable": analysis_mapping[field]}
                for field in ["treatment_emergent", "soc", "pt"]
            ]
    else:
        synthetic_mappings = [
            {"target_dataset": analysis_mapping["dataset"], "target_variable": analysis_mapping[field]}
            for field in required_fields
        ]
    code, analysis_issues = _analysis_program(payload, synthetic_mappings, analysis["rules"])

    snapshot_basis = {
        "materials": sorted((doc["filename"], doc.get("sha256", ""), doc["role"]) for doc in documents),
        "confirmed_rule_ids": sorted(confirmed_rule_ids),
        "analysis_rule_ids": sorted(analysis_rule_ids),
        "analysis_task": task,
        "analysis_mapping": analysis_mapping,
        "mode": "existing_adam_analysis_only",
    }
    snapshot_id = _sha(json.dumps(snapshot_basis, ensure_ascii=False, sort_keys=True))[:20]
    code = code.replace(" * Source: ADaM dataset", f" * Snapshot ID: {snapshot_id}\n * MODE: analysis of an existing ADaM dataset; no SDTM-to-ADaM derivation is generated.\n * Source: ADaM dataset", 1)
    referenced_rules = [rule for rule in analysis["rules"] if rule["id"] in set(analysis_rule_ids)]
    static_issues = _static_check_generated(code, referenced_rules)
    if role_notes:
        static_issues.extend({"severity": "待核", "title": "材料角色待核", "detail": note} for note in role_notes)
    return {
        "program": code,
        "program_sha256": _sha(code),
        "snapshot_id": snapshot_id,
        "materials": snapshot_basis["materials"],
        "confirmed_rule_ids": snapshot_basis["confirmed_rule_ids"],
        "analysis_task": task,
        "analysis_rule_ids": snapshot_basis["analysis_rule_ids"],
        "analysis_mapping": analysis_mapping,
        "generation_mode": "existing_adam_analysis_only",
        "status": "基于已有 ADaM 的分析候选已生成，待独立审查",
        "static_issues": static_issues,
        "structural_issues": analysis_issues,
        "mappings": [],
        "execution": "未运行；此模式读取已制备的 ADaM 数据，不生成 SDTM→ADaM 衍生变量，也不执行 SAS。",
        "completion_claim": "执行前须核对 SAS 路径、ADaM 数据版本、人群标志生成程序和 SAP 口径。候选程序不构成统计结论。",
        "scope_note": "本候选直接读取所选 ADaM 数据集。FASFL/SAFFL 等派生标志由申请人已制备的数据提供，相关来源和生成逻辑应另行通过申请人 SAS 与 SAP 审阅。",
    }


def _static_check_generated(code: str, rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    issues = []
    macro_calls = {name.lower() for name in re.findall(r"%([A-Za-z_]\w*)\s*\(", code)}
    built_in_macro_functions = {"sysfunc", "qsysfunc", "eval", "sysevalf", "superq", "quote", "bquote", "nrstr", "str"}
    external_calls = macro_calls - built_in_macro_functions
    if re.search(r"%include\b", code, re.I) or external_calls:
        issues.append({"severity": "待核", "title": "存在宏/外部程序调用", "detail": "需提供并核对定义；当前生成模板应避免外部依赖。"})
    if "TODO:" in code or "INCOMPLETE:" in code:
        issues.append({"severity": "未完成", "title": "程序包含待补逻辑", "detail": "连接键、统计方法或来源依据未明确；不能作为完整程序交付。"})
    for rule in rules:
        if f"Rules: {rule['id']}" not in code:
            issues.append({"severity": "待核", "title": "规则未关联到生成代码", "detail": f"{rule['id']} 未在源码注释中找到。"})
    if re.search(r"(?m)^\s*(?:if\b[^;]*\bthen\s+)?[A-Za-z_]\w*\s*=\s*['\"]?\d+(?:\.\d+)?\s*;", code, re.I):
        issues.append({"severity": "待核", "title": "发现常量赋值", "detail": "核对是否有规则依据；常量赋值本身不等于错误。"})
    return issues


def generate_sdtm_program(documents: list[dict[str, Any]], payload: dict[str, Any]) -> dict[str, Any]:
    analysis = analyze_sdtm_review(documents)
    mappings, errors = _checked_mappings(payload, analysis)
    if errors:
        raise ValueError(" ".join(errors))
    snapshot_basis = {
        "materials": sorted((d["filename"], d.get("sha256", ""), d["role"]) for d in documents),
        "confirmed_rule_ids": sorted(payload.get("confirmed_rule_ids", [])),
        "mappings": mappings,
        "analysis_task": payload.get("analysis_task", ""),
        "analysis_rule_ids": sorted(payload.get("analysis_rule_ids", [])),
        "analysis_mapping": payload.get("analysis_mapping", {}),
        "program_variant": payload.get("program_variant", "primary"),
        "sensitivity": payload.get("sensitivity", {}),
    }
    snapshot_id = _sha(json.dumps(snapshot_basis, ensure_ascii=False, sort_keys=True))[:20]
    analysis_code, analysis_issues = _analysis_program(payload, mappings, analysis["rules"])
    code, structural_issues = _render_sas(
        mappings,
        [d["filename"] for d in documents if d.get("role") == "sdtm_define"],
        mode=payload.get("program_variant", "primary"),
        sensitivity=payload.get("sensitivity"),
        include_analysis_placeholder=not bool(analysis_code),
    )
    if analysis_code:
        code = code + "\n" + analysis_code
    code = code.replace(" * Variant: primary", f" * Variant: primary\n * Snapshot ID: {snapshot_id}")
    referenced_rule_ids = {rid for row in mappings for rid in row["rule_ids"]}
    referenced_rule_ids.update(payload.get("analysis_rule_ids", []))
    check_issues = _static_check_generated(code, [r for r in analysis["rules"] if r["id"] in referenced_rule_ids])
    mapped_targets = {(row["target_dataset"].upper(), row["target_variable"].upper()) for row in mappings}
    unresolved_targets = []
    for item in analysis["lineage"]["unresolved"]:
        pieces = item["target"].split(".")
        if len(pieces) >= 2 and (pieces[-2].upper(), pieces[-1].upper()) in mapped_targets:
            unresolved_targets.append(item["target"])
    if unresolved_targets:
        check_issues.append({"severity": "待核", "title": "ADaM 定义仍有未追溯来源变量", "detail": "、".join(unresolved_targets[:30])})
    if not analysis["metadata"]["adam"]:
        check_issues.append({"severity": "待核", "title": "未提供 ADaM define.xml", "detail": "目标变量名称由审评员手工填写；须依据申请人源码或已确认规则复核目标定义。"})
    sha = _sha(code)
    return {
        "program": code,
        "program_sha256": sha,
        "snapshot_id": snapshot_id,
        "materials": snapshot_basis["materials"],
        "confirmed_rule_ids": snapshot_basis["confirmed_rule_ids"],
        "status": "部分生成；主要统计分析步骤待规则支持" if structural_issues or check_issues else "候选源码已生成，待独立审阅",
        "static_issues": check_issues,
        "structural_issues": structural_issues + analysis_issues,
        "mappings": mappings,
        "analysis_task": payload.get("analysis_task", ""),
        "analysis_rule_ids": snapshot_basis["analysis_rule_ids"],
        "analysis_mapping": snapshot_basis["analysis_mapping"],
        "execution": "未运行；PoC 不连接临床数据，也不执行 SAS。",
        "completion_claim": "静态检查记录不等同于 SAS 运行验证或统计结论正确。",
    }


def generate_sensitivity_program(documents: list[dict[str, Any]], payload: dict[str, Any]) -> dict[str, Any]:
    analysis = analyze_sdtm_review(documents)
    rule_material = "\n".join(
        document.get("text", "")
        for document in documents
        if document.get("role") in {"screened_rules", "report_methods"}
    )
    normalized_rule_material = re.sub(r"\s+", " ", rule_material).casefold()
    if (
        "lugano 2014" in normalized_rule_material
        and "cheson 2007" in normalized_rule_material
        and "sensitivity analysis" in normalized_rule_material
        and "efficacy evaluable set" in normalized_rule_material
    ):
        raise ValueError(
            "本研究 SAP 定义了多个敏感性分析组合（评估标准与分析集均有变化）。"
            "当前单变量表达式替换接口不能表达这些组合，请先建立逐方案字段映射和主程序差异，"
            "不能用通用候选冒充完整敏感性分析。"
        )
    primary_payload = {
        "confirmed_rule_ids": payload.get("confirmed_rule_ids", []),
        "mappings": payload.get("mappings", []),
        "analysis_task": payload.get("analysis_task", ""),
        "analysis_rule_ids": payload.get("analysis_rule_ids", []),
        "analysis_mapping": payload.get("analysis_mapping", {}),
        "analysis_scope_confirmed": payload.get("analysis_scope_confirmed", False),
    }
    primary = generate_sdtm_program(documents, primary_payload)
    if payload.get("base_program_sha256") != primary["program_sha256"]:
        raise ValueError("主要结果程序版本已变化；请重新确认基准程序，再生成敏感性程序。")
    if primary["structural_issues"] or primary["static_issues"]:
        raise ValueError("当前阶段三只形成了衍生代码候选，尚无完整的主要统计分析程序；请先补充并确认 SAP 支持的主要分析步骤，再生成敏感性程序。")
    if primary_payload["analysis_task"] not in {"continuous", "binary", "km"}:
        raise ValueError("敏感性分析需要一个已生成的连续、二分类或 KM 主要疗效分析程序。")
    rule_id = payload.get("adjustment_rule_id", "")
    rule = next((item for item in analysis["rules"] if item["id"] == rule_id), None)
    approved = set(payload.get("confirmed_rule_ids", []))
    if not rule or rule_id not in approved:
        raise ValueError("敏感性调整必须引用本次已确认的规则摘录。")
    quote = re.sub(r"\s+", " ", str(payload.get("adjustment_evidence_quote", "")).strip())
    source_text = re.sub(r"\s+", " ", rule["text"]).strip()
    if not quote or quote.casefold() not in source_text.casefold():
        raise ValueError("调整依据引文必须能在所选规则摘录中逐字找到；未找到时保留待核。")
    target_variable = str(payload.get("target_variable", "")).strip()
    adjusted_expression = str(payload.get("adjusted_expression", "")).strip()
    change_reason = str(payload.get("change_reason", "")).strip()
    if not any(row["target_variable"] == target_variable for row in primary["mappings"]):
        raise ValueError("调整对象不在主要结果程序已确认的目标变量中。")
    if not adjusted_expression or len(adjusted_expression) > 300 or re.search(r"[;\n\r%&]|/\*|\*/", adjusted_expression):
        raise ValueError("调整后表达式为空或包含未允许的代码控制字符。")
    if not re.fullmatch(r"[A-Za-z0-9_.'" + '"' + r"()+*/<>=!,: -]+", adjusted_expression):
        raise ValueError("调整后表达式包含未支持字符。")
    if not change_reason:
        raise ValueError("请说明调整目的；该说明需由审评员依据所引材料确认。")
    sensitivity = {
        "rule_id": rule_id,
        "target_variable": target_variable,
        "adjusted_expression": adjusted_expression,
        "change_reason": change_reason[:500],
    }
    sensitivity_payload = {
        **primary_payload,
        "program_variant": "sensitivity",
        "sensitivity": sensitivity,
    }
    generated = generate_sdtm_program(documents, sensitivity_payload)
    code = generated["program"].replace(
        " * Variant: sensitivity",
        f" * Variant: sensitivity based on primary SHA256 {primary['program_sha256']}",
    )
    return {
        "program": code,
        "program_sha256": _sha(code),
        "base_program_sha256": primary["program_sha256"],
        "adjustment_rule": {"id": rule["id"], "source": rule["source"], "location": rule["location"], "quote": quote},
        "status": "候选敏感性源码已生成，待独立审阅",
        "static_issues": generated["static_issues"],
        "structural_issues": generated["structural_issues"],
        "analysis_task": primary_payload["analysis_task"],
        "execution": "未运行；调整内容来自审评员选择并引用的已筛选材料。",
    }


def _sensitivity_variant_evidence(rule_docs: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """Locate full bullet/paragraph quotations that state each study variant."""
    specs = (
        ("lugano_fas", "lugano 2014", "fas"),
        ("cheson_ircev", "cheson 2007", "irc efficacy evaluable set"),
        ("lugano_ircev", "lugano 2014", "irc efficacy evaluable set"),
    )
    best: dict[str, dict[str, str]] = {}
    for doc in rule_docs:
        found: dict[str, dict[str, str]] = {}
        text = str(doc.get("text", ""))
        current_page = None
        section_active = False
        chunks: list[tuple[str, str]] = []
        current_lines: list[str] = []
        current_location = ""
        for line in text.splitlines():
            page_marker = re.fullmatch(r"\[PDF 第 (\d+) 页\]", line.strip())
            if page_marker:
                current_page = page_marker.group(1)
                continue
            stripped = line.strip()
            if re.search(r"5\.2\.8\.2\s*[.]?\s*Sensitivity Analysis", stripped, re.I):
                section_active = True
                current_lines = []
                current_location = f"PDF 第 {current_page} 页" if current_page else "SAP 提取文本"
                continue
            if section_active and re.search(r"5\.2\.8\.3\s*[.]?\s*Secondary Efficacy", stripped, re.I):
                if current_lines:
                    chunks.append((current_location, " ".join(current_lines)))
                section_active = False
                current_lines = []
                continue
            if not section_active or not stripped:
                continue
            if stripped.startswith(("•", "●", "▪", "◦", "-")):
                if current_lines:
                    chunks.append((current_location, " ".join(current_lines)))
                current_lines = [stripped.lstrip("•●▪◦- ").strip()]
                current_location = f"PDF 第 {current_page} 页" if current_page else "SAP 提取文本"
            elif current_lines and not re.search(r"Confidential Page", stripped, re.I):
                current_lines.append(stripped)
        if current_lines:
            chunks.append((current_location, " ".join(current_lines)))
        # Plain text SAP may not carry section headings/bullet markers. Allow
        # a conservative one-paragraph fallback while still matching exact
        # source text later on the generation endpoint.
        if not chunks:
            chunks = [("SAP 提取文本", line.strip()) for line in text.splitlines() if line.strip()]
        for location, quote in chunks:
            normalized = re.sub(r"\s+", " ", quote).casefold()
            if not (re.search(r"\borr\b", normalized) and re.search(r"\birc\b", normalized)):
                continue
            matches = [
                key for key, criterion, population in specs
                if criterion in normalized and re.search(r"\b" + population + r"\b", normalized)
            ]
            # One broad summary listing multiple methods is not three
            # independent quotations. Do not mix different SAP versions.
            if len(matches) == 1 and matches[0] not in found:
                found[matches[0]] = {
                    "source": str(doc.get("filename", "")),
                    "source_sha256": doc.get("sha256", ""),
                    "location": location,
                    "quote": re.sub(r"\s+", " ", quote).strip(),
                }
        if len(found) > len(best):
            best = found
    return best


def has_study_orr_spec(documents: list[dict[str, Any]]) -> bool:
    """Only enable the optional ORR profile for a compatible SAP."""
    rules_text = "\n".join(doc.get("text", "") for doc in documents
                           if doc.get("role") in {"screened_rules", "report_methods"})
    normalized = re.sub(r"\s+", " ", rules_text).casefold()
    return all(phrase in normalized for phrase in
               ("lugano 2014", "cheson 2007", "sensitivity analysis", "efficacy evaluable set"))


def assess_sensitivity_readiness(
    documents: list[dict[str, Any]],
    *,
    primary_program_ready: bool = False,
    primary_program_source: str = "",
) -> dict[str, Any]:
    """Report evidence and input readiness for sensitivity-program work.

    This performs no patient-level analysis and never treats missing inputs as
    approval. It is a preflight for the study-specific sensitivity workflow.
    """
    documents, role_notes = _validate_documents(documents)
    define_docs = [doc for doc in documents if doc.get("role") == "adam_define"]
    rule_docs = [doc for doc in documents if doc.get("role") in {"screened_rules", "report_methods"}]
    main_programs = [doc for doc in documents if doc.get("role") == "main_analysis_sas"]
    primary_sources = [doc.get("text", "") for doc in main_programs]
    if primary_program_ready and primary_program_source:
        primary_sources.append(primary_program_source)
    primary_issues = []
    categories = {}
    for source in dict.fromkeys(primary_sources):
        primary_issues.extend(study_orr_primary_issues(source))
        if not primary_issues:
            try:
                categories = study_orr_categories(source)
            except ValueError as error:
                primary_issues.append(str(error))
    if len(primary_sources) == 2 and len(main_programs) == 1 and (
        primary_sources[0].replace("\r\n", "\n").replace("\r", "\n") != primary_sources[1]
    ):
        primary_issues.append("本次选择的主要结果程序和登记文件不一致，请重新确认程序版本。")
    if len(main_programs) > 1:
        primary_issues.append("已登记多份主程序，请在中心验证选择本次使用的版本。")
    test_source = any(is_test_source(source) for source in primary_sources)
    main_program_material_ready = (len(main_programs) == 1 or primary_program_ready) and not primary_issues
    table_shells = [doc for doc in documents if doc.get("role") in {"tfl", "table_shell"}]

    parsed_adam = [parse_define_xml(doc["text"], "adam_define", doc["filename"]) for doc in define_docs]
    definitions_by_file: list[dict[str, set[str]]] = []
    for item in parsed_adam:
        fields_by_dataset: dict[str, set[str]] = defaultdict(set)
        for variable in item["variables"]:
            fields_by_dataset[str(variable.get("dataset", "")).upper()].add(
                str(variable.get("variable", "")).upper()
            )
        definitions_by_file.append(fields_by_dataset)

    has_expected_sensitivity = has_study_orr_spec(rule_docs)
    required_data_fields = {
        "ADSL": {"USUBJID", "FASFL", "IRCEVFL"},
        "ADRS": {"USUBJID", "PARAMCD", "RSEVAL", "AVALC"},
    }
    matching_define = next(
        (
            fields_by_dataset
            for fields_by_dataset in definitions_by_file
            if all(
                dataset in fields_by_dataset and required_fields.issubset(fields_by_dataset[dataset])
                for dataset, required_fields in required_data_fields.items()
            )
        ),
        None,
    )
    field_gaps = []
    if not define_docs:
        field_gaps.append("未提供 ADaM define.xml")
    elif matching_define is None:
        for dataset, required_fields in required_data_fields.items():
            matching_fields = set().union(*(fields.get(dataset, set()) for fields in definitions_by_file))
            if not any(dataset in fields for fields in definitions_by_file):
                field_gaps.append(f"define.xml 缺少 {dataset} 数据集定义")
            else:
                missing_fields = sorted(required_fields - matching_fields)
                if missing_fields:
                    field_gaps.append(f"{dataset} 缺少字段定义：{', '.join(missing_fields)}")
        if not field_gaps:
            field_gaps.append("所需字段分散在不同 ADaM define.xml 文件中；请先确认它们属于同一研究和同一版本")

    core_generator_fields = {
        "ADSL": {"USUBJID", "FASFL", "IRCEVFL", "COHORT"},
        "ADRS": {"USUBJID", "PARAMCD", "AVALC", "RSEVAL", "RSEVALID", "DTYPE", *categories},
    }
    generator_field_gaps: list[str] = []
    if not define_docs:
        generator_field_gaps.append("未提供 ADaM define.xml")
    else:
        generator_matching_defines = [
            fields for fields in definitions_by_file
            if all(
                dataset in fields and required_fields.issubset(fields[dataset])
                for dataset, required_fields in core_generator_fields.items()
            )
        ]
        combined_fields = {
            dataset: set().union(*(item.get(dataset, set()) for item in definitions_by_file))
            for dataset in core_generator_fields
        }
        if len(generator_matching_defines) > 1:
            generator_field_gaps.append("有多份适用的 ADaM define.xml，请仅保留本轮核对的版本。")
        elif not generator_matching_defines and all(
            required_fields.issubset(combined_fields.get(dataset, set()))
            for dataset, required_fields in core_generator_fields.items()
        ):
            generator_field_gaps.append("ADSL 与 ADRS 生成字段分散在不同 define.xml 文件中，无法证明属于同一版本")
        elif not generator_matching_defines:
            for dataset, required_fields in core_generator_fields.items():
                absent = sorted(required_fields - combined_fields.get(dataset, set()))
                if absent:
                    generator_field_gaps.append(f"{dataset} 缺少生成所需字段定义：{', '.join(absent)}")
        else:
            generator_field_gaps = []

    variant_evidence = _sensitivity_variant_evidence(rule_docs)
    checks = [
        {
            "key": "sap",
            "title": "SAP 关键条款候选定位",
            "ready": bool(rule_docs) and has_expected_sensitivity,
            "required_for_generation": True,
            "detail": (
                "材料中识别到 Cheson 2007、Lugano 2014、敏感性分析及疗效可评价集相关候选文字。"
                "页码统计不参与准备状态判定，仍需审评员对照获批 SAP 确认原文、版本和适用口径。"
                if rule_docs and has_expected_sensitivity
                else "未提供 SAP / 经审评筛选规则材料，或未能同时定位主要标准、敏感性分析和疗效可评价集相关文字。"
            ),
        },
        {
            "key": "adam_definitions",
            "title": "相关 ADaM 数据集和字段定义",
            "ready": bool(define_docs) and not field_gaps,
            "required_for_generation": True,
            "detail": "; ".join(field_gaps) if field_gaps else "define.xml 中找到 ADSL、ADRS 及核心候选字段；字段编码和实际数据值仍需核对。",
        },
        {
            "key": "primary_program",
            "title": "主要 ORR 分析程序材料",
            "ready": main_program_material_ready,
            "required_for_generation": True,
            "detail": (
                "请核对主程序。" + "；".join(primary_issues)
                if primary_issues else
                "主程序源码已标注测试用途，本轮候选仅供流程核对。"
                if test_source else
                "已登记主程序，请核对文件版本、分析人群、评估标准和统计步骤。"
                if main_programs else
                "已关联程序复核阶段的快照，请核对其与本研究主分析的对应关系。"
                if primary_program_ready else
                "在“资料与来源”第⑤栏登记主分析 SAS 并重新解析，或选用“程序复核”的主程序快照。ADRS 衍生源码只负责生成分析数据。"
            ),
        },
        {
            "key": "tfl",
            "title": "对应 TFL / 表壳",
            "ready": bool(table_shells),
            "required_for_generation": False,
            "detail": "已登记 TFL 或表壳材料；仍须逐项核对其与 SAP 的输出要求一致。" if table_shells else "未提供表壳，可继续生成源码。最终表格版式待核对。",
        },
        {
            "key": "variants",
            "title": "三种组合的文字候选",
            "ready": has_expected_sensitivity and len(variant_evidence) == 3,
            "required_for_generation": True,
            "detail": "识别到候选组合：Lugano 2014 / FAS、Cheson 2007 / IRC 疗效可评价集、Lugano 2014 / IRC 疗效可评价集；须按完整 SAP 人工确认。"
            if has_expected_sensitivity and len(variant_evidence) == 3
            else "尚未逐条定位三项 ORR 方案。其他研究可选择按主程序修改。",
        },
        {
            "key": "center_execution",
            "title": "获批数据环境中的执行与独立复核",
            "ready": False,
            "required_for_generation": False,
            "detail": "需由中心在获批 SAS 环境使用受试者级 ADaM 数据运行；本 PoC 不接收患者数据，也不执行 SAS。",
        },
        {
            "key": "generator_fields",
            "title": "三方案程序字段定义",
            "ready": not generator_field_gaps,
            "required_for_generation": True,
            "detail": "找到生成 ORR/BOR 候选所需的 ADSL、ADRS 字段定义；字段取值和编码仍须逐项确认。"
            if not generator_field_gaps else "; ".join(generator_field_gaps),
        },
    ]
    blockers = [check["detail"] for check in checks if check.get("required_for_generation") and not check["ready"]]
    if role_notes:
        blockers.extend(role_notes)
    can_generate = not blockers
    return {
        "status": "ready_for_expert_configuration" if can_generate else "blocked_missing_inputs",
        "can_generate_study_program": can_generate,
        "program_generator_status": "三方案必需材料已找到，请核对具体规则和字段。" if can_generate else "生成前请先补齐必需材料。",
        "can_execute_or_validate_results": False,
        "sensitivity_variants": [
            {"assessment": "IRC Lugano 2014", "population": "FAS", "outputs": "ORR、BOR、靶病灶最大及各访视肿瘤缩小汇总与清单"},
            {"assessment": "IRC Cheson 2007", "population": "IRC 疗效可评价集", "outputs": "ORR、BOR"},
            {"assessment": "IRC Lugano 2014", "population": "IRC 疗效可评价集", "outputs": "ORR、BOR"},
        ] if has_expected_sensitivity and len(variant_evidence) == 3 else [],
        "variant_evidence_candidates": variant_evidence,
        "checks": checks,
        "blockers": blockers,
        "materials": {
            "rule_documents": [doc["filename"] for doc in rule_docs],
            "adam_defines": [doc["filename"] for doc in define_docs],
            "main_analysis_programs": [doc["filename"] for doc in main_programs],
            "table_shells": [doc["filename"] for doc in table_shells],
        },
        "test_source": test_source,
        "note": "本页是材料前置检查。‘已找到’只表示文件或候选字段存在，不代表规则、研究版本、字段编码或程序已经批准；三种组合仍须对照完整 SAP 由专家确认。",
    }
