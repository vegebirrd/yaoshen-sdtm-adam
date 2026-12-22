"""Build independent sensitivity edits from the selected study's own SAS and rules.

The local matcher handles literal filters and explicit same-table substitutions.
It is deliberately conservative about macro expansion, ambiguous names and joins.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .sdtm_review import _metadata_bundle, _rule_candidates, _validate_documents
from .sensitivity import (
    _REF, _STRING, _sas_tokens, annotate_patch_impacts, generate_sensitivity_candidate,
    sas_inventory, validate_primary_source,
)

_NUMBER = r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)"
_VALUE = rf"(?:{_STRING}|{_NUMBER})"
_COMPARE = re.compile(
    rf"(?<![A-Za-z0-9_.&%])({_REF})\s*(<=|>=|~=|\^=|=|<|>)\s*({_VALUE})(?![A-Za-z0-9_])"
)
_SUBSTITUTE = re.compile(
    rf"(?:用|以|使用)\s*({_REF})\s*(?:替代|代替|替换)\s*({_REF})(?![A-Za-z0-9_])"
    rf"|\breplace\s+({_REF})\s+with\s+({_REF})\b"
    rf"|(?:将|把)\s*({_REF})\s*(?:换成|改为|替换为)\s*({_REF})(?![A-Za-z0-9_])", re.I
)
_TYPES = {"integer": "integer", "float": "float", "double": "float", "decimal": "float",
          "text": "text", "string": "text", "char": "text"}
_MAX_VARIANTS = 20


def _sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _metadata(docs, steps):
    definitions, notes = _metadata_bundle([doc for doc in docs if doc["role"] == "adam_define"])
    if notes or not definitions["adam"]:
        raise ValueError("请先在第②栏提供可解析的 ADaM define.xml。" + " ".join(notes))
    inputs, derived = set(), set()
    for step in steps:
        inputs.update(step["reads"] - derived)
        derived.update(step["writes"])
    used = {ref.split(".")[-1] for ref in inputs}
    matches = []
    for doc in definitions["adam"]:
        found = {}
        for ds in doc["datasets"]:
            name = ds["name"].upper()
            if name in used:
                if name in found:
                    raise ValueError(f"{name} 在同一份定义中出现多次，请选定唯一版本。")
                found[name] = {}
        for item in doc["variables"]:
            name, field = item["dataset"].upper(), item["variable"].upper()
            if name in found:
                if field in found[name]:
                    raise ValueError(f"{name}.{field} 的定义重复，无法确定版本。")
                found[name][field] = item["type"].lower()
        if found:
            matches.append(found)
    if len(matches) > 1:
        raise ValueError("主程序读入的数据集对应多份 ADaM 定义，请仅保留本研究同一版本的定义。")
    fields = matches[0] if matches else {}
    unknown = {ref for ref in inputs if ref.split(".")[-1] not in fields}
    warnings = []
    if unknown:
        warnings.append("主程序引用的外部表未在 ADaM 定义中定位：" + "、".join(sorted(unknown)))
    for name in fields:
        if sum(ref.split(".")[-1] == name for ref in inputs) > 1:
            warnings.append(f"主程序从多个库读入 {name}，请核实适用的库和数据版本。")
    if not fields:
        warnings.append("主程序未直接引用可与本轮定义匹配的数据集，请核对主程序、宏和 ADaM 版本。")
    return fields, warnings


def _context(documents, payload):
    docs, notes = _validate_documents(documents)
    if notes:
        raise ValueError("；".join(notes))
    primary = payload.get("primary_program")
    if not isinstance(primary, dict):
        raise ValueError("请先选择本轮主程序快照。")
    source = validate_primary_source(docs, primary)
    base = payload.get("primary_rule_id")
    ids = payload.get("variant_rule_ids")
    confirmed = payload.get("confirmed_rule_ids")
    if not isinstance(base, str) or not isinstance(ids, list) or not (1 <= len(ids) <= _MAX_VARIANTS):
        raise ValueError("请关联一条主分析规则，并选择 1 至 20 条调整规则。")
    if not all(isinstance(item, str) for item in ids) or len(set(ids + [base])) != len(ids)+1:
        raise ValueError("每个调整方案须选择不同于主分析的独立规则。")
    if not isinstance(confirmed, list) or not all(isinstance(item, str) for item in confirmed) or any(
        rid not in confirmed for rid in [base, *ids]
    ):
        raise ValueError("所选主分析和各调整条款须先在规则审阅中核对。")
    selected = [base, *ids]
    rules = [rule for rule in _rule_candidates(docs) if rule["id"] in selected]
    by_id = {r["id"]: r for r in rules}
    if len(rules) != len(selected) or set(by_id) != set(selected):
        raise ValueError("无法在本轮材料中唯一定位所选规则，请核对文件版本。")
    if len({r["text"].casefold() for r in rules}) != len(rules):
        raise ValueError("同一条原文不能重复作为不同方案，请核对规则。")
    for rule in rules:
        files = [d for d in docs if d["role"] in {"screened_rules", "report_methods"}
                 and d["filename"] == rule["source"]]
        if len(files) != 1:
            raise ValueError("存在同名的规则材料，请仅保留本轮版本。")
    steps = sas_inventory(source)
    fields, warnings = _metadata(docs, steps)
    signature = {
        "source": [primary["snapshot_id"], _sha(source)],
        "rules": selected,
        "documents": sorted((d["filename"], d["role"], d.get("sha256", ""), _sha(d["text"])) for d in docs),
    }
    plan_id = _sha(json.dumps(signature, sort_keys=True, ensure_ascii=False))
    return docs, source, steps, fields, warnings, by_id[base], [by_id[i] for i in ids], plan_id


def _resolve(field, fields):
    qualifier, _, name = field.upper().rpartition(".")
    owners = [ds for ds in fields if (not qualifier or ds == qualifier) and name in fields[ds]]
    if len(owners) != 1:
        raise ValueError(f"{field} 在主程序使用的数据集中不存在或有多种来源。")
    ds = owners[0]
    kind = _TYPES.get(fields[ds][name])
    if not kind:
        raise ValueError(f"{ds}.{name} 的类型暂不支持自动推断。")
    return ds, name, kind


def _literal_type(value):
    if re.fullmatch(r"[+-]?\d+", value):
        return "integer"
    if re.fullmatch(_NUMBER, value):
        return "float"
    if re.fullmatch(_STRING, value) and not re.search(r"[&%\r\n]", value):
        return "text"
    raise ValueError("目标值含动态引用或表达式，请人工核对。")


def _substitution(quote):
    match = list(_SUBSTITUTE.finditer(quote))
    if not match:
        return None
    if len(match) > 1:
        raise ValueError("同一条款包含多项字段替换，需逐项核对。")
    m = match[0]
    return (m[2], m[1]) if m[1] else (m[3], m[4]) if m[3] else (m[5], m[6])


def _change(base, variant, fields):
    """Require one explicit change and a matching primary-rule reference."""
    if re.search(r"不(?:得|应|再)?(?:使用|采用|改用|替换|将|把)|禁止|不建议|排除|或|可选|\b(?:not|exclude|instead of|or)\b", variant, re.I):
        raise ValueError("调整条款存在否定或备选条件，请人工核对。")
    substitution = _substitution(variant)
    comparisons = list(_COMPARE.finditer(variant))
    if substitution and not comparisons:
        old, new = substitution
        ds, field, kind = _resolve(old, fields)
        new_ds, replacement, new_kind = _resolve(new, fields)
        if (ds, kind) != (new_ds, new_kind) or field == replacement:
            raise ValueError("替换字段必须属于同一张表、类型相符且名称不同。")
        if not re.search(rf"(?<![A-Za-z0-9_]){field}(?![A-Za-z0-9_])", base, re.I):
            raise ValueError(f"主分析条款未明确引用 {field}。")
        return ds, field, None, replacement, None
    if substitution or len(comparisons) not in (1, 2):
        raise ValueError("未找到一项可唯一确定的字段比较或替换，请核对调整范围。")
    change = comparisons[-1]
    ds, replacement, kind = _resolve(change[1], fields)
    field = replacement
    if len(comparisons) == 2:
        # Two conditions form one edit only when the rule says so explicitly.
        prior = comparisons[0]
        connector = variant[prior.end():change.start()].strip().casefold()
        if connector not in ("改为", "换成", "替换为", "调整为", "改成", "→", "->", "with", "to"):
            raise ValueError("同一条款含多个比较条件，无法确定替换方向。")
        previous_ds, field, previous_type = _resolve(prior[1], fields)
        if (previous_ds, previous_type) != (ds, kind):
            raise ValueError("原条件与新条件的来源表或字段类型不同，请核对。")
    originals = [m for m in _COMPARE.finditer(base) if m[1].upper().split(".")[-1] == field]
    if len(originals) != 1 or _resolve(originals[0][1], fields)[0] != ds:
        raise ValueError(f"主分析条款未唯一明确 {ds}.{field} 的原条件。")
    original = originals[0]
    if len(comparisons) == 2 and prior.groups()[1:] != original.groups()[1:]:
        raise ValueError("调整条款所指的原条件与主分析条款不一致。")
    for match in [original, change]:
        literal_type = _literal_type(match[3])
        if literal_type != kind and (kind, literal_type) != ("float", "integer"):
            raise ValueError(f"{ds}.{field} 的定义类型与条件值不一致。")
        if re.match(r"\s*[\+\-\*\/=%]|[.]\d", match.string[match.end():]):
            raise ValueError("条件含复合表达式，请人工核对。")
    if field == replacement and original.groups()[1:] == change.groups()[1:]:
        raise ValueError("主分析和敏感性分析的条件相同，请核对。")
    return ds, field, original.groups()[1:], replacement, change.groups()[1:]


def _proposal(source, steps, fields, base, rule):
    ds, field, old, replacement, target = _change(base["text"], rule["text"], fields)
    matches = []
    word = re.compile(rf"(?<![A-Za-z0-9_.&%]){field}(?![A-Za-z0-9_])", re.I)
    for step in steps:
        for start, masked in step["statements"]:
            before = source[start:start+len(masked)]
            if old:
                if not re.match(r"(?:where|if)\b", masked, re.I) or re.search(r"\b(?:then|or)\b|\bnot\s*\(", masked, re.I):
                    continue
                for m in word.finditer(masked):
                    if not re.search(r"\b(?:where|if|and)\s*\(*\s*$", masked[:m.start()], re.I):
                        continue
                    test = _COMPARE.match(before, m.start())
                    if not test or test.groups()[1:] != old:
                        continue
                    if re.match(r"\s*[\+\-\*\/=%]|[.]\d", before[test.end():]):
                        continue
                    boundary = test.start(3) if target[0] == old[0] else test.start(2)
                    value = target[1] if target[0] == old[0] else "".join(target)
                    after = before[:boundary] + value + before[test.end():]
                    if field != replacement:
                        after = after[:m.start()] + replacement + after[m.end():]
                    matches.append((step, before, after))
            else:
                for m in word.finditer(masked):
                    if not re.match(r"^(?:time|model|var|by|strata|class|where|if|weight|freq)\b", masked, re.I):
                        raise ValueError(f"{field} 还出现在其他步骤或声明中，请核实依赖范围。")
                    matches.append((step, before, before[:m.start()] + replacement + before[m.end():]))
    if len(matches) != 1:
        raise ValueError(f"主程序中可对应 {field} 的位置有 {len(matches)} 处，请人工定位。")
    step, before, after = matches[0]
    if source.count(before) != 1 or len(step["reads"]) != 1 or next(iter(step["reads"])).split(".")[-1] != ds:
        raise ValueError("原语句或来源表无法唯一定位，请人工核对依赖。")
    if len(before) > 20000 or len(after) > 20000:
        raise ValueError("原语句超过可处理的长度，请人工定位具体改动。")
    if old:
        attr = f"{ds}.{field} 的筛选条件"
        rationale = f"根据调整条款将 {field}{''.join(old)} 改为 {replacement}{''.join(target)}。"
    else:
        attr = f"{ds}.{field} 的分析字段"
        rationale = f"根据调整条款用 {replacement} 替代 {field}。"
    line = source.count("\n", 0, source.index(before))+1
    patch = dict(
        rule_id=rule["id"], evidence_quote=rule["text"], affected_step=f"{step['name']} · L{line}",
        rationale=rationale, before=before, after=after, line_start=line, line_end=line+before.count("\n")
    )
    annotate_patch_impacts(source, source.replace(before, after), [patch])
    return attr, [patch]


def _scenarios(source, steps, fields, base, variants, warnings):
    rows = []
    for rule in variants:
        notes = list(warnings)
        attribute, patches = "", []
        if not notes:
            try:
                attribute, patches = _proposal(source, steps, fields, base, rule)
            except ValueError as exc:
                notes.append(str(exc))
        rows.append({
            "rule_id": rule["id"], "attribute": attribute,
            "primary_definition": base["text"], "sensitivity_definition": rule["text"],
            "patches": patches, "warnings": notes,
        })
    return rows


def prepare_plan(documents: list[dict[str, Any]], payload: dict[str, Any]) -> dict[str, Any]:
    """Suggest changes using only this upload. No suggestions are automatically approved."""
    _, source, steps, fields, warnings, base, variants, token = _context(documents, payload)
    return {
        "plan_id": token, "primary_rule_id": base["id"],
        "datasets": [{"name": ds, "fields": list(items)} for ds, items in fields.items()],
        "warnings": warnings,
        "scenarios": _scenarios(source, steps, fields, base, variants, warnings),
    }


def _check_revised_statements(source, steps, fields, candidate, proposed):
    """Verify identifiable new direct-input fields and actual changes, ignoring comments."""
    expected = [_sas_tokens(edit["after"]) for edit in proposed["patches"]]
    original = {source[start:start+len(text)] for step in steps for start, text in step["statements"]}
    derived = set()
    for step in sas_inventory(candidate):
        inputs = step["reads"] - derived
        derived.update(step["writes"])
        ds = next(iter(inputs)).split(".")[-1] if len(inputs) == len(step["reads"]) == 1 else ""
        for start, masked in step["statements"]:
            statement = candidate[start:start+len(masked)]
            if statement in original:
                continue
            tokens = _sas_tokens(statement)
            if tokens in expected:
                expected.remove(tokens)
            if ds not in fields:
                continue
            # A WHERE applied to a direct input must use its input columns.
            # Don't guess the types of newly computed variables or macro results.
            if re.match(r"^where\s", masked, re.I):
                for match in _COMPARE.finditer(statement):
                    if not masked[match.start():match.end(1)].strip():
                        continue
                    name = match[1].upper()
                    if "." in name:
                        continue
                    if name not in fields[ds]:
                        raise ValueError(f"{ds}.{name} 未在本次输入数据定义中找到。")
                    kind = _TYPES.get(fields[ds][name])
                    actual = _literal_type(match[3])
                    if kind and actual != kind and (kind, actual) != ("float", "integer"):
                        raise ValueError(f"{ds}.{name} 的筛选值与定义类型不一致。")
            timing = re.match(rf"^time\s+({_REF})\s*\*\s*({_REF})\s*\(", masked, re.I)
            if timing:
                for field in timing.groups():
                    if field.upper() not in fields[ds]:
                        raise ValueError(f"{ds}.{field} 未在本次输入数据定义中找到。")
    if expected:
        raise ValueError("实际修改与已定位的调整条件不一致，请核对生成内容。")


def generate_plan(documents: list[dict[str, Any]], payload: dict[str, Any]) -> dict[str, Any]:
    """Generate each selected result independently, then return the batch atomically."""
    if payload.get("primary_program_reviewed") is not True:
        raise ValueError("请先核对主程序的适用研究及版本。")
    docs, source, steps, fields, warnings, base, variants, token = _context(documents, payload)
    if payload.get("plan_id") != token:
        raise ValueError("材料、主程序或规则选择已变更，请重新准备方案。")
    rows = payload.get("scenarios")
    if not isinstance(rows, list) or not 1 <= len(rows) <= len(variants):
        raise ValueError("请选择至少一个已核对的方案。")
    if not all(isinstance(row, dict) and isinstance(row.get("rule_id"), str) for row in rows):
        raise ValueError("调整方案格式无效。")
    by_id = {row["rule_id"]: row for row in rows}
    if len(by_id) != len(rows) or not set(by_id).issubset({rule["id"] for rule in variants}):
        raise ValueError("方案重复或不属于本轮选择。")
    if not fields:
        raise ValueError("请先对照本轮 ADaM 定义和主程序，核实并明确实际输入数据集。")
    proposals = _scenarios(source, steps, fields, base, variants, warnings)
    programs = []
    for rule, proposed in zip(variants, proposals):
        rid = rule["id"]
        if rid not in by_id:
            continue
        row = by_id[rid]
        if row.get("confirmed") is not True:
            raise ValueError(f"{rid} 尚未逐项核对。")
        patches = row.get("patches")
        if not isinstance(patches, list) or not patches or any(
            not isinstance(patch, dict) or patch.get("rule_id") != rid for patch in patches
        ):
            raise ValueError(f"{rid} 缺少代码改动或引用了其他方案的规则。")
        if row.get("primary_definition") != base["text"] or row.get("sensitivity_definition") != rule["text"]:
            raise ValueError(f"{rid} 的主分析或调整口径与已核对原文不一致，请重新准备。")
        result = generate_sensitivity_candidate(docs, {
            "primary_program": payload["primary_program"], "primary_program_reviewed": True,
            "confirmed_rule_ids": [base["id"], rid], "patches": patches,
            "adjustment": {
                "specification_confirmed": True, "attribute": row.get("attribute"),
                "primary_definition": base["text"], "sensitivity_definition": rule["text"],
            },
        })
        _check_revised_statements(source, steps, fields, result["program"], proposed)
        if any(other["program_sha256"] == result["program_sha256"] for other in programs):
            raise ValueError(f"{rid} 与另一个方案生成了相同程序，请核对规则和改动。")
        programs.append({
            **result, "rule_id": rid, "primary_rule_id": base["id"],
            "primary_rule": base, "rule": rule, "warnings": proposed["warnings"],
        })
    return {"plan_id": token, "programs": programs, "warnings": warnings}

