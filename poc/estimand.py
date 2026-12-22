"""Local and consented model suggestions for estimand review, never approvals."""
from __future__ import annotations

from collections import defaultdict
import json
import re
import time

from .ai_traceability import get_tracer
from .llm import model_prompt_metadata, review_with_model, safe_model_config
from .sdtm_review import _rule_candidates, _validate_documents


# Match statements, not isolated endpoint acronyms, study drug mentions or table headers.
_PATTERNS = {
    "treatment": re.compile(
        r"治疗条件|治疗方案(?:[：:]|为)|干预措施|试验组.{0,50}对照组|接受.{1,36}(?:治疗|给药)|"
        r"\btreatment (?:conditions?|regimens?|arms?)\s*(?:[:：]|is\b|are\b)|"
        r"\b(?:patients|subjects|participants) (?:will be |are )?(?:randomi[sz]ed|assigned) to\b|"
        r"\b(?:receive|administered|given)\b.{0,60}\b(?:mg|placebo|twice daily|once daily)\b", re.I),
    "population": re.compile(
        r"目标人群|分析人群|研究人群|入组人群|分析集|可评[价估]集|"
        r"\b(?:(?:target|analysis|study|patient) population|(?:analysis|evaluable) set|"
        r"FAS|ITT|mITT|PPS|per.protocol population|intention.to.treat)\b", re.I),
    "endpoint": re.compile(
        r"主要(?:疗效|有效性|安全性)?(?:终点|指标)|终点变量|研究终点|结局变量|(?:分析|终点).{0,28}第\s*\d+\s*[周日天月]|"
        r"\b(?:primary (?:efficacy |safety )?(?:end ?point|outcome|variable)|"
        r"endpoint (?:variable|is)|outcome variable)\b", re.I),
    "intercurrent": re.compile(
        r"伴发事件|并发事件处理策略|治疗策略法|假想策略|治疗中策略|复合策略|主要分层策略|"
        r"(?:停药|救援治疗|补救治疗|换药).{0,50}(?:仍纳入|仍收集|按.{1,15}处理|假设|忽略|视为)|"
        r"\b(?:intercurrent events?|treatment policy|hypothetical strategy|composite strategy|"
        r"while.on.treatment strategy|principal stratum strategy)\b|"
        r"\b(?:regardless of|irrespective of|despite) (?:treatment discontinuation|rescue medication)\b", re.I),
    "summary": re.compile(
        r"(?:群体|人群)(?:层面)?(?:的)?汇总|汇总(?:方式|方法|指标|统计量)|组间(?:均值|比例|风险)?差|"
        r"均值差|风险差|比值比|风险比|置信区间|"
        r"\b(?:population.level summary|summary measure|difference in (?:means|proportions|rates)|"
        r"mean difference|(?:risk|odds|hazard) ratio|risk difference|"
        r"confidence intervals?|Clopper.?Pearson|Kaplan.?Meier)\b", re.I),
}
_SENS = re.compile(r"敏感性(?:分析|检验|方案|情景)|替代分析|\b(?:sensitivity (?:analys\w+|scenarios?)|alternative analysis)\b", re.I)
_PRIMARY = re.compile(r"主要?分析|主要(?:疗效)?终点|主估计目标|\bprimary (?:analysis|estimand|(?:efficacy )?endpoint)\b", re.I)
_SECTION = re.compile(r"^(?:#{1,6}\s*|\d+(?:\.\d+)*[.、]?\s+|第[一二三四五六七八九十\d]+[章节])")
_BULLET = re.compile(r"^[•●▪◦*\-]\s*")
_MODEL_TASK = "estimand_candidates"
_LIMIT = 24


def _space(text):
    return re.sub(r"\s+([,.;:])", r"\1", " ".join(text.split()))


def _statements(document):
    """Retain original page or line attribution even for wrapped PDF instructions."""
    pdf = document["kind"] == "pdf"
    lines = document["text"].splitlines()
    sensitivity_section = False
    page = None
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if pdf:
            marker = re.fullmatch(r"\[PDF 第 (\d+) 页\]", line)
            if marker:
                page = int(marker[1])
                continue
        if not line or re.match(r"(?i)^confidential page|^\*\*\*", line):
            continue
        location = f"PDF 物理第 {page} 页" if page else f"提取文本第 {number} 行"
        stripped = re.sub(r"^\[(?:段落|表格) [^\]]+\]\s*", "", line)
        bullet = _BULLET.match(stripped)
        sensitivity = bool(_SENS.search(stripped))
        heading = bool(_SECTION.match(stripped) or stripped.endswith((":", "：")))
        if heading and not bullet:
            sensitivity_section = sensitivity
        elif not bullet and _PRIMARY.search(stripped) and not sensitivity:
            sensitivity_section = False
        if sensitivity and (heading or len(stripped) < 85 and not re.search(r"[.。；;]", stripped)):
            sensitivity_section = True
        kind = "sensitivity" if sensitivity or sensitivity_section else "primary"
        if heading and not bullet and len(stripped) < 120 and not re.search(
            r"[，,。;；]|[:：]\s*\S|\b(?:includes?|is|are|will|using)\b|采用|为|使用", stripped, re.I
        ):
            continue
        text = _BULLET.sub("", line) if bullet else line
        # A candidate can have a longer PDF reading context than an individual
        # extracted rule. Preserve the original first line for rule resolution.
        first = _space(text)
        if pdf:
            pieces = [text]
            for following in lines[number:number+8]:
                nxt = following.strip()
                if (not nxt or _SECTION.match(nxt) or _BULLET.match(nxt)
                        or nxt.startswith(("[PDF 第", "***")) or
                        (not bullet and re.search(r"[.。;；]$", pieces[-1]))):
                    break
                pieces.append(nxt)
            text = _space(" ".join(pieces))
        if len(text) >= 6:
            yield location, first, text[:850], kind, bool(bullet)


def _evidence(documents):
    # rule IDs are always generated by the rules engine, never by a model.
    rules = {}
    for rule in _rule_candidates(documents):
        key = (rule["source"], rule["location"], _space(rule["text"]))
        rules.setdefault(key, rule["id"])
    evidence = []
    for doc in documents:
        for location, first, context, kind, bullet in _statements(doc):
            key = (doc["filename"], location)
            bound = context if (*key, context) in rules else first
            rid = rules.get((*key, bound), "")
            attrs = [name for name, pattern in _PATTERNS.items() if pattern.search(first)]
            if kind == "sensitivity" and (bullet or _SENS.search(first)):
                attrs = [name for name, pattern in _PATTERNS.items() if pattern.search(context)]
                if re.search(r"评估标准|评价标准|更换终点|\b(?:evaluated by|criteria|assessment method)\b", context, re.I):
                    if "endpoint" not in attrs:
                        attrs.append("endpoint")
            if not attrs and not re.search(r"估计目标|估计对象|\bestimand\b", first, re.I):
                continue
            if len(first) < 6 and context == first:
                continue
            priority = (4 if _PRIMARY.search(first) else 0) + (2 if rid else 0)
            if kind == "sensitivity" and bullet:
                priority += 6
            if re.search(r"\b(?:subgroups?|secondary|safety|exploratory|forest plots?)\b|次要|亚组", first, re.I):
                priority -= 3
            if re.search(r"Clopper.?Pearson|汇总方式|summary measure", first, re.I):
                priority += 2
            if re.search(r"疗效可评|\befficacy evaluable set\b", first, re.I):
                priority += 1
            evidence.append((priority, attrs, {
                "source": doc["filename"], "source_sha256": doc.get("sha256", ""),
                "location": location, "rule_id": rid, "rule_quote": bound if rid else "", "kind": kind,
                "quote": context, "source_type": "local",
            }))
    return sorted(evidence, key=lambda e: -e[0])


def _local(evidence):
    rows, seen = [], set()
    counts = defaultdict(int)
    for _, attrs, item in evidence:
        for attr in attrs:
            key = (attr, item["kind"])
            quote = item["quote"]
            if counts[key] >= _LIMIT or (key, item["source"], quote) in seen:
                continue
            seen.add((key, item["source"], quote))
            counts[key] += 1
            # Prefer a complete sentence over a truncated second sentence.
            sentences = re.split(r"(?<=。)|(?<=\.)\s+(?=[A-Z])", quote)
            value = next((text for text in sentences if _PATTERNS[attr].search(text) and len(text) > 8), quote)
            row = dict(item, attribute=attr, value=value)
            if item["rule_id"] and item["rule_quote"] != quote and not _PATTERNS[attr].search(item["rule_quote"]):
                row.update(rule_id="", rule_quote="")
            rows.append(row)
    return rows


def _context(evidence):
    # Keep evidence bounded, with a chance for each attribute even in large SAPs.
    ranked, counts = [], defaultdict(int)
    for _, attrs, item in evidence:
        group = (item["kind"], next(iter(attrs), "other"))
        ranked.append((counts[group], item))
        counts[group] += 1
    selected, size = {}, 0
    for _, item in sorted(ranked, key=lambda pair: pair[0]):
        if size + len(item["quote"]) > 13500 or len(selected) >= 70:
            continue
        selected[str(len(selected)+1)] = item
        size += len(item["quote"])
    return selected


def _model_rows(candidates, selected):
    seen, rows = set(), []
    for raw in candidates[:20]:
        item = selected.get(str(raw.get("evidence_id")))
        attr, kind = raw.get("attribute"), raw.get("kind")
        quote, value = raw.get("quote"), raw.get("value")
        if (not item or not isinstance(attr, str) or attr not in _PATTERNS
                or kind != item["kind"]
                or not isinstance(quote, str) or not isinstance(value, str)
                or not 6 <= len(quote.strip()) <= 850 or not 1 <= len(value.strip()) <= 400
                or _space(quote) not in item["quote"]):
            continue
        # The verified original material supplies the location and rule binding.
        key = (attr, kind, item["source"], item["location"], _space(quote))
        if key not in seen:
            seen.add(key)
            row = dict(item, attribute=attr, kind=kind, source_type="ai",
                       quote=_space(quote), value=value.strip())
            # PDF context can extend beyond a single indexed rule. A quote from
            # the following sentence cannot confirm that rule on its own.
            if row["quote"] not in item["rule_quote"]:
                row.update(rule_id="", rule_quote="")
            rows.append(row)
    return rows


def _assist(selected_docs, evidence, result):
    selected = _context(evidence)
    if not selected:
        result["model_status"] = "no_evidence"
        result["warnings"].append("所选材料未定位到估计目标相关原文，未调用模型。")
        return
    content = [{"evidence_id": key, "kind": item["kind"], "text": item["quote"]}
               for key, item in selected.items()]
    docs = [dict(role="estimand_context", filename="estimand_evidence.json", kind="json",
                 text=json.dumps(content, ensure_ascii=False))]
    try:
        metadata = model_prompt_metadata(docs, task=_MODEL_TASK)
    except ValueError:
        result["model_status"] = "not_configured"
        result["warnings"].append("模型配置不可用，尚未发送原文。请核对模型配置或继续本地审阅。")
        return
    tracer = get_tracer()
    invocation = tracer.create_invocation(
        task_type=_MODEL_TASK, model_config=safe_model_config(),
        input_materials=[{"filename": d["filename"], "role": "screened_rules",
                          "sha256": d.get("sha256", ""),
                          "characters": sum(len(s["quote"]) for s in selected.values() if s["source"] == d["filename"])}
                         for d in selected_docs],
        prompt_config={"template_version": "estimand-evidence-v1",
                       "variables": {"evidence_count": len(selected), "prompt_characters": metadata["prompt_characters"]},
                       "full_prompt_sha256": metadata["full_prompt_sha256"], "preview": metadata["preview"]})
    result["model_invocation_id"] = invocation
    started = time.perf_counter()
    try:
        answer = review_with_model(docs, task=_MODEL_TASK)
        raw = answer["candidates"]
        accepted = _model_rows(raw, selected)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        code = getattr(exc, "status_code", None)
        msg = "模型请求失败，已保留本地候选。" + (f"服务商 HTTP {code}。" if code else "")
        result["warnings"].append(msg)
        result["model_status"] = "failed"
        tracer.record_output(invocation, {"candidate_count": 0}, "estimand_candidates", success=False,
                             error=msg, execution_time_ms=(time.perf_counter()-started)*1000,
                             provider_status_code=code, provider_request_id=getattr(exc, "request_id", ""))
        return
    result.update(model_status="succeeded", model_candidate_count=len(accepted))
    result["candidates"].extend(accepted)
    if not accepted:
        result["warnings"].append("模型未返回可核对原文的候选，请查阅本地证据。")
    elif len(accepted) < len(raw):
        result["warnings"].append("部分模型建议重复、引文不匹配或格式不完整，已排除。")
    tracer.record_output(invocation, {"candidate_count": len(accepted), "source_quote_match_count": len(accepted),
                                      "raw_count": len(raw)}, "estimand_candidates",
                         execution_time_ms=(time.perf_counter()-started)*1000,
                         provider_status_code=answer.get("provider_status_code"),
                         provider_request_id=str(answer.get("request_id", "")))


def review_estimands(documents, body):
    if body.get("no_clinical_data_attested") is not True:
        raise ValueError("请确认本轮材料不含受试者记录或临床结果。")
    use_model = body.get("use_model", False)
    if not isinstance(use_model, bool):
        raise ValueError("use_model 必须为布尔值。")
    # Explicit roles only. Do not let an inferred role authorize outbound content.
    _validate_documents(documents)
    eligible = {i: d for i, d in enumerate(documents) if d.get("role") == "screened_rules"}
    if not eligible:
        raise ValueError("请在第③栏上传研究方案或 SAP 规则材料。")
    if len({d["filename"] for d in eligible.values()}) < len(eligible):
        raise ValueError("方案或 SAP 文件名重复，请区分材料版本后重新解析。")
    if use_model:
        if body.get("model_use_confirmed") is not True:
            raise ValueError("请明确授权发送所选方案或 SAP 的相关原文。")
        indices = body.get("model_source_indices")
        if (not isinstance(indices, list) or not indices or
                any(type(i) is not int or i not in eligible for i in indices) or len(set(indices)) != len(indices)):
            raise ValueError("请选择获准发送的第③栏方案或 SAP 文件。")
    evidence = _evidence(list(eligible.values()))
    result = {"candidates": _local(evidence), "warnings": [], "model_status": "not_requested"}
    if not result["candidates"]:
        result["warnings"].append("尚未匹配到明确的估计目标条款，请核对方案、SAP 正文和扫描件文字层。")
    if use_model:
        selected = [eligible[i] for i in indices]
        names = {d["filename"] for d in selected}
        _assist(selected, [item for item in evidence if item[2]["source"] in names], result)
    return result
