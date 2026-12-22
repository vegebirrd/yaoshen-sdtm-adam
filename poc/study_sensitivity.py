"""Deterministic, study-configured ORR sensitivity program candidates.

This module reads metadata and source text only. It never reads patient-level
ADaM data and never invokes SAS. Generated SAS is a reviewable candidate that
must be checked and run in the approved analysis environment.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .documents import parse_define_xml
from .sdtm_review import (
    _has_embedded_clinical_rows,
    _sensitivity_variant_evidence,
    _validate_documents,
    analyze_sdtm_review,
    is_test_source,
    study_orr_categories,
    study_orr_primary_issues,
)


VARIANTS = (
    {
        "id": "lugano_fas",
        "title": "IRC Lugano 2014 · FAS",
        "population_flag": "FASFL",
        "bor_paramcd": "BESTOR14",
        "orr_paramcd": "ORR14",
        "criterion": "Lugano 2014",
        "outputs": ["ORR", "BOR", "靶病灶最大百分比缩小", "逐访视靶病灶百分比缩小", "waterfall 图"],
        "tumor_outputs": True,
    },
    {
        "id": "cheson_ircev",
        "title": "IRC Cheson 2007 · IRC 疗效可评价集",
        "population_flag": "IRCEVFL",
        "bor_paramcd": "BESTOR07",
        "orr_paramcd": "ORR07",
        "criterion": "Cheson 2007",
        "outputs": ["ORR", "BOR"],
        "tumor_outputs": False,
    },
    {
        "id": "lugano_ircev",
        "title": "IRC Lugano 2014 · IRC 疗效可评价集",
        "population_flag": "IRCEVFL",
        "bor_paramcd": "BESTOR14",
        "orr_paramcd": "ORR14",
        "criterion": "Lugano 2014",
        "outputs": ["ORR", "BOR"],
        "tumor_outputs": False,
    },
)

IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sas_quote(value: Any, label: str, *, required: bool = True) -> str:
    text = str(value if value is not None else "").strip()
    if required and not text:
        raise ValueError(f"请确认并填写{label}。")
    if len(text) > 120 or any(ch in text for ch in "\r\n\x00"):
        raise ValueError(f"{label}包含不支持的内容。")
    return "'" + text.replace("'", "''") + "'"


def _sas_ident(value: Any, label: str, *, required: bool = True) -> str:
    text = str(value if value is not None else "").strip()
    if not text and not required:
        return ""
    if not IDENTIFIER.fullmatch(text):
        raise ValueError(f"{label}必须是有效的 SAS 名称。")
    return text.upper()


def _sas_comment(value: Any, limit: int = 180) -> str:
    return re.sub(r"[\r\n\x00]+", " ", str(value if value is not None else "")).replace("*/", "* /")[:limit]


def _define_fields(documents: list[dict[str, Any]], required: dict[str, set[str]]) -> tuple[dict[str, set[str]], list[dict[str, Any]]]:
    define_docs = [doc for doc in documents if doc.get("role") == "adam_define"]
    if not define_docs:
        raise ValueError("请先上传 ADaM define.xml。")
    parsed = [parse_define_xml(doc.get("text", ""), "adam_define", doc.get("filename", "")) for doc in define_docs]
    candidates = []
    missing = []
    for item in parsed:
        fields: dict[str, set[str]] = {}
        for variable in item["variables"]:
            fields.setdefault(str(variable.get("dataset", "")).upper(), set()).add(
                str(variable.get("variable", "")).upper()
            )
        gaps = [
            f"{dataset}.{name}" for dataset, names in required.items()
            for name in sorted(names - fields.get(dataset, set()))
        ]
        if not gaps:
            candidates.append((fields, [item]))
        else:
            missing.append(f"{item['filename']} 缺少 " + "、".join(gaps))
    if not candidates:
        raise ValueError("三方案所需字段须来自同一份 ADaM define.xml。" + "；".join(missing))
    if len(candidates) > 1:
        raise ValueError("有多份适用的 ADaM define.xml，请仅保留本轮核对的版本。")
    return candidates[0]


def _check_mapped_fields(fields: dict[str, set[str]], dataset: str, variables: list[str], label: str) -> list[str]:
    missing = sorted(set(variables) - fields.get(dataset.upper(), set()))
    return [f"{label} {dataset}.{name} 未在本轮 ADaM define.xml 中找到" for name in missing]


def _normalize_quote(text: str) -> str:
    """Match PDF bullet text even when the extractor wraps lines or spaces punctuation."""
    text = re.sub(r"^[•●▪◦-]\s*", "", text.strip())
    return re.sub(r"\s+([,.;:])", r"\1", re.sub(r"\s+", " ", text)).casefold()


def _program_header(variant: dict[str, Any], study_id: str, base_sha: str, rule_id: str, *, test_source: bool) -> str:
    study_id = _sas_comment(study_id, 120)
    rule_id = _sas_comment(rule_id, 80)
    return f"""/*
Study-configured ORR sensitivity analysis candidate
Study: {study_id}
Variant: {variant['title']}
Workflow status: {'SOFTWARE TEST ONLY - NOT A REAL STUDY PROGRAM' if test_source else 'Study-configured candidate'}
Reference primary-analysis SAS SHA-256: {base_sha}
Confirmed SAP rule ID: {rule_id}
Status: candidate source only. This program has NOT been run or validated.
Data boundary: no patient-level ADaM records were read by the workbench.
The primary program is referenced for traceability. This is an independent
summary program over existing ADaM response records, not a text-edited copy.
*/
"""


def _variant_program(variant: dict[str, Any], common: dict[str, Any], base_sha: str, rule_id: str,
                     tumor: dict[str, Any] | None = None, *, test_source: bool = False,
                     categories: dict[str, str] | None = None) -> tuple[str, list[str]]:
    sid = str(common.get("study_id", "study-not-confirmed")).strip() or "study-not-confirmed"
    subject = _sas_ident(common.get("subject_variable", "USUBJID"), "受试者编号字段")
    cohort = _sas_ident(common.get("cohort_variable", "COHORT"), "队列字段")
    pop_flag = variant["population_flag"]
    pop_value = _sas_quote(common.get("population_flag_value", "Y"), "分析集标志取值")
    cohort_value = _sas_quote(common.get("cohort_value", ""), "SAP 指定的 Cohort 1 实际取值")
    assessor_var = _sas_ident(common.get("assessor_variable", "RSEVAL"), "评估者字段")
    assessor_value = _sas_quote(common.get("assessor_value", ""), "IRC 评估者字段取值")
    assessor_id_var = _sas_ident(common.get("assessor_id_variable", "RSEVALID"), "评估者标识字段")
    assessor_id_value = _sas_quote(common.get("assessor_id_value", ""), "IRC 评估者标识取值")
    response_yes = _sas_quote(common.get("response_yes_value", "是"), "ORR 应答取值")
    derived_type_var = _sas_ident(common.get("derived_type_variable", "DTYPE"), "派生记录类型字段")
    derived_type_value = _sas_quote(common.get("derived_type_value", "派生"), "派生记录类型取值")
    rule_location = str(common.get("rule_location", "SAP 5.2.8.1–5.2.8.2"))
    rule_location_comment = _sas_comment(rule_location)
    # Apply the same variant filters in all ADRS selections and duplicate checks.
    adrs_filters = [
        f"strip(r.{assessor_var})={assessor_value}",
        f"strip(r.{assessor_id_var})={assessor_id_value}",
        f"strip(r.{derived_type_var})={derived_type_value}",
    ]
    for name, value in (categories or {}).items():
        adrs_filters.append(f"strip(r.{name})={_sas_quote(value, name)}")
    adrs_filter = "\n      and ".join(adrs_filters)

    outputs = variant["outputs"] if tumor and tumor.get("confirmed") is True else ["ORR", "BOR"]
    code = _program_header(variant, sid, base_sha, rule_id, test_source=test_source)
    code += f"""
/* Rule location: {rule_location_comment}
   Candidate outputs: {', '.join(outputs)}.
   ORR denominator is the full confirmed population from ADSL. Subjects without
   an ORR record remain in the denominator and are counted as non-responders.
*/

/* Set this path in the approved SAS environment before execution. */
libname adam "&ADAM_PATH";

%let _variant_id={variant['id']};
%let _population_flag={pop_flag};
%let _cohort_variable={cohort};
%let _subject={subject};
%let _adrs_assessor_var={assessor_var};
%let _adrs_assessor_value={assessor_value};
%let _adrs_assessor_id_var={assessor_id_var};
%let _adrs_assessor_id_value={assessor_id_value};
%let _derived_type_var={derived_type_var};
%let _derived_type_value={derived_type_value};
%let _orr_yes={response_yes};

/* Refuse duplicate subject keys instead of silently selecting a row. */
proc sql noprint;
  select count(*) into :_population_n trimmed from adam.adsl
    where upcase(strip({pop_flag}))=upcase(strip({pop_value}))
      and strip({cohort})={cohort_value};
  select count(*) into :_adsl_dup trimmed from (
    select {subject} from adam.adsl
    where upcase(strip({pop_flag}))=upcase(strip({pop_value}))
      and strip({cohort})={cohort_value}
    group by {subject} having count(*)>1
  );
quit;
%macro _stop_on_duplicate_adsl;
  %if %sysevalf(&_population_n = 0) %then %do;
    %put ERROR: The confirmed analysis population is empty. Check cohort and flag values.;
    %abort cancel;
  %end;
  %if %sysevalf(&_adsl_dup > 0) %then %do;
    %put ERROR: Duplicate subject rows found in the analysis population in ADSL.;
    %abort cancel;
  %end;
%mend;
%_stop_on_duplicate_adsl;

data work._sens_population;
  set adam.adsl;
  where upcase(strip({pop_flag}))=upcase(strip({pop_value}))
    and strip({cohort})={cohort_value};
  if missing({subject}) then do;
    put "ERROR: Missing subject identifier in ADSL population.";
    abort cancel;
  end;
  keep {subject};
run;

/* There must be at most one derived BOR row per subject and criterion. */
proc sql noprint;
  select count(*) into :_bor_dup trimmed from (
    select r.{subject} from adam.adrs as r
    inner join work._sens_population as p on r.{subject}=p.{subject}
    where upcase(strip(r.paramcd))=upcase("{variant['bor_paramcd']}")
      and {adrs_filter}
    group by r.{subject} having count(*)>1
  );
  select count(*) into :_orr_dup trimmed from (
    select r.{subject} from adam.adrs as r
    inner join work._sens_population as p on r.{subject}=p.{subject}
    where upcase(strip(r.paramcd))=upcase("{variant['orr_paramcd']}")
      and {adrs_filter}
    group by r.{subject} having count(*)>1
  );
quit;
%macro _stop_on_duplicate_adrs;
  %if %sysevalf(&_bor_dup > 0 or &_orr_dup > 0) %then %do;
    %put ERROR: Multiple derived BOR or ORR records per subject. Review ADaM before analysis.;
    %abort cancel;
  %end;
%mend;
%_stop_on_duplicate_adrs;

proc sql;
  create table work._sens_bor as
  select r.{subject}, strip(r.avalc) as bor length=80
  from adam.adrs as r
  inner join work._sens_population as p on r.{subject}=p.{subject}
  where upcase(strip(r.paramcd))=upcase("{variant['bor_paramcd']}")
    and {adrs_filter};

  create table work._sens_orr as
  select r.{subject}, strip(r.avalc) as orr_value length=80
  from adam.adrs as r
  inner join work._sens_population as p on r.{subject}=p.{subject}
  where upcase(strip(r.paramcd))=upcase("{variant['orr_paramcd']}")
    and {adrs_filter};
quit;

/* Create one record per population subject. Missing ORR rows count as 0. */
proc sort data=work._sens_population; by {subject}; run;
proc sort data=work._sens_bor; by {subject}; run;
proc sort data=work._sens_orr; by {subject}; run;
data work._sens_subject;
  merge work._sens_population(in=in_pop)
        work._sens_bor
        work._sens_orr;
  by {subject};
  if in_pop;
  if missing(bor) then bor='Missing';
  if upcase(strip(bor)) in (
    'NE','UNK','UN','NA','NOT AVAILABLE (NOT REPORTED/NOT DONE)',
    '不可测量','不可用（未报告/未进行）','不可评估','不存在','不明确','未查'
  ) then bor='NE';
  response=0;
  if strip(orr_value)={response_yes} then response=1;
  if response ne (upcase(strip(bor)) in ('CR','PR')) then do;
    put 'ERROR: Inconsistent ORR and BOR. Check subject-level derivations.';
    abort cancel;
  end;
  label response='Objective response (CR or PR)';
run;

/* BOR category counts include NE and missing. */
proc freq data=work._sens_subject;
  tables bor / missing;
  title "BOR by category - {variant['title']}";
run;

/* Direct Clopper-Pearson limits also cover samples with no positive response,
   for which a binomial procedure may not find a positive response level. */
data work._sens_orr_summary;
  set work._sens_subject end=lastrow;
  denominator+1;
  responders+response;
  observed+(not missing(orr_value));
  if lastrow then do;
    if observed=0 then do;
      put 'ERROR: No non-missing ORR found. Check assessment and parameter filters.';
      abort cancel;
    end;
    orr=responders/denominator;
    if responders=0 then lower95=0;
    else lower95=quantile('BETA',0.025,responders,denominator-responders+1);
    if responders=denominator then upper95=1;
    else upper95=quantile('BETA',0.975,responders+1,denominator-responders);
    output;
  end;
  keep responders denominator orr lower95 upper95;
  format orr lower95 upper95 percent9.2;
run;
proc print data=work._sens_orr_summary noobs;
  title "ORR and exact 95% CI - {variant['title']}";
run;
"""

    blockers: list[str] = []
    if variant["tumor_outputs"]:
        if tumor and tumor.get("confirmed") is True:
            t_dataset = _sas_ident(tumor.get("dataset", "ADTR"), "肿瘤缩小数据集")
            t_param_var = _sas_ident(tumor.get("parameter_variable", "PARAMCD"), "肿瘤指标编码字段")
            t_param_value = _sas_quote(tumor.get("parameter_value", ""), "靶病灶 SPD 参数编码")
            t_change_var = _sas_ident(tumor.get("percent_change_variable", "PCHG"), "肿瘤缩小百分比字段")
            t_visit_var = _sas_ident(tumor.get("visit_variable", "AVISIT"), "分析访视字段")
            t_date_var = _sas_ident(tumor.get("date_variable", "ADT"), "分析日期字段")
            t_assessor_var = _sas_ident(tumor.get("assessor_variable", "TREVAL"), "肿瘤评估者字段")
            t_assessor_value = _sas_quote(tumor.get("assessor_value", ""), "IRC 肿瘤评估者取值")
            t_assessor_id_var = _sas_ident(tumor.get("assessor_id_variable", "TREVALID"), "肿瘤评估者标识字段")
            t_assessor_id_value = _sas_quote(tumor.get("assessor_id_value", ""), "IRC 肿瘤评估者标识取值")
            t_group_var = _sas_ident(tumor.get("target_group_variable", "TRGRPID"), "靶病灶分组字段")
            t_group_value = _sas_quote(tumor.get("target_group_value", ""), "靶病灶分组取值")
            t_end_var = _sas_ident(tumor.get("window_end_variable", ""), "SAP 分析窗口终止日期字段")
            # Define fields are checked by the caller. A window end date must
            # be a documented, pre-derived date covering every SAP stop rule.
            code += f"""
/* The following tumor-reduction outputs depend on the confirmed mappings
   above. The end-date field must represent the earliest applicable SAP stop
   date (progression, death, withdrawal of consent, subsequent anti-tumor
   therapy, or data cut-off). */
proc sql noprint;
  select count(*) into :_missing_end trimmed
  from work._sens_population as p inner join adam.adsl as a on p.{subject}=a.{subject}
  where missing(a.{t_end_var});
  select count(*) into :_tumor_dup trimmed from (
    select t.{subject}, t.{t_visit_var} from adam.{t_dataset} as t
    inner join work._sens_population as p on t.{subject}=p.{subject}
    inner join adam.adsl as a on t.{subject}=a.{subject}
    where upcase(strip(t.{t_param_var}))=upcase({t_param_value})
      and strip(t.{t_assessor_var})={t_assessor_value}
      and strip(t.{t_assessor_id_var})={t_assessor_id_value}
      and strip(t.{t_group_var})={t_group_value}
      and not missing(t.{t_change_var})
      and not missing(t.{t_date_var})
      and not missing(a.{t_end_var}) and t.{t_date_var}<=a.{t_end_var}
    group by t.{subject}, t.{t_visit_var} having count(*)>1
  );
quit;
%macro _stop_on_duplicate_tumor;
  %if %sysevalf(&_missing_end > 0) %then %do;
    %put ERROR: Missing analysis window end date. Check SAP stopping criteria.;
    %abort cancel;
  %end;
  %if %sysevalf(&_tumor_dup > 0) %then %do;
    %put ERROR: More than one selected target-lesion SPD record per subject/visit.;
    %abort cancel;
  %end;
%mend;
%_stop_on_duplicate_tumor;

proc sql;
  create table work._sens_tumor as
  select t.{subject}, t.{t_visit_var} as visit length=120,
         t.{t_date_var} as analysis_date, t.{t_change_var} as pct_change
  from adam.{t_dataset} as t
  inner join adam.adsl as a on t.{subject}=a.{subject}
  inner join work._sens_population as p on t.{subject}=p.{subject}
  where upcase(strip(t.{t_param_var}))=upcase({t_param_value})
    and strip(t.{t_assessor_var})={t_assessor_value}
    and strip(t.{t_assessor_id_var})={t_assessor_id_value}
    and strip(t.{t_group_var})={t_group_value}
    and not missing(t.{t_change_var})
    and not missing(t.{t_date_var})
    and not missing(a.{t_end_var}) and t.{t_date_var}<=a.{t_end_var};
quit;

proc means data=work._sens_tumor n mean std median q1 q3 min max;
  class visit;
  var pct_change;
  title "Target-lesion percent change by visit - {variant['title']}";
run;

proc sql;
  create table work._sens_max_tumor as
  select {subject}, min(pct_change) as max_tumor_reduction_pct
  from work._sens_tumor group by {subject};
quit;

proc means data=work._sens_max_tumor n mean std median q1 q3 min max;
  var max_tumor_reduction_pct;
  title "Maximum target-lesion percent reduction - {variant['title']}";
run;

/* Listing and waterfall candidate. NE and missing BOR are excluded per SAP. */
proc sql;
  create table work._sens_waterfall as
  select m.{subject}, m.max_tumor_reduction_pct, b.bor
  from work._sens_max_tumor as m
  inner join work._sens_bor as b on m.{subject}=b.{subject}
  where not missing(b.bor) and upcase(strip(b.bor)) ne 'NE';
quit;
proc print data=work._sens_waterfall label;
  var {subject} max_tumor_reduction_pct bor;
  title "Subject listing for maximum target-lesion reduction - {variant['title']}";
run;
proc sort data=work._sens_waterfall; by max_tumor_reduction_pct; run;
data work._sens_waterfall;
  set work._sens_waterfall;
  subject_order=_n_;
run;
proc sgplot data=work._sens_waterfall;
  vbar subject_order / response=max_tumor_reduction_pct group=bor;
  refline 0 / axis=y;
  xaxis label='Subjects ordered by maximum percent reduction';
  yaxis label='Maximum percent change from baseline';
  title "Waterfall plot - {variant['title']}";
run;
"""
        else:
            blockers.append(
                "方案1还需要确认 ADTR 的靶病灶 SPD 参数编码、IRC 评估者/分组取值，以及一个覆盖进展、死亡、撤回同意、后续抗肿瘤治疗和数据截止的分析窗口终止日期字段；本程序只包含 ORR/BOR。"
            )

    return code, blockers


def generate_study_sensitivity_programs(documents: list[dict[str, Any]], payload: dict[str, Any]) -> dict[str, Any]:
    """Generate three separately traceable ORR sensitivity SAS candidates.

    The supplied primary analysis program is version-bound as the reference
    artifact. The candidates summarize the existing ADaM response records with
    deterministic SAS code. No clinical rows are read or executed here.
    """
    docs, role_notes = _validate_documents(documents)
    if role_notes:
        raise ValueError("；".join(role_notes))
    main_programs = [doc for doc in docs if doc.get("role") == "main_analysis_sas"]
    primary_snapshot = payload.get("primary_program")
    if primary_snapshot is not None and not isinstance(primary_snapshot, dict):
        raise ValueError("主要结果 SAS 快照格式无效。")
    if primary_snapshot:
        if not primary_snapshot.get("snapshot_id") or primary_snapshot.get("structural_issues"):
            raise ValueError("主要结果程序缺少快照编号或存在未处理的结构项。")
        base_source = str(primary_snapshot.get("text", ""))
        base_sha = _sha(base_source)
        if primary_snapshot.get("sha256") != base_sha:
            raise ValueError("程序复核阶段的主要结果程序指纹不匹配，请重新生成并确认当前程序快照。")
        primary_reference = str(primary_snapshot.get("snapshot_id") or "程序复核阶段的主要结果程序快照")
    else:
        if len(main_programs) != 1:
            raise ValueError("请登记一份主要结果分析 SAS 或选择“程序复核”生成的主程序快照。")
        base_source = main_programs[0].get("text", "")
        base_sha = str(main_programs[0].get("sha256") or _sha(base_source))
        primary_reference = main_programs[0]["filename"]
    if payload.get("base_program_sha256") != base_sha:
        raise ValueError("主要结果 SAS 文件版本与确认的 SHA-256 不一致，请重新解析并确认基准程序。")
    if primary_snapshot and main_programs:
        normalized_sources = [doc["text"].replace("\r\n", "\n").replace("\r", "\n") for doc in main_programs]
        if normalized_sources != [base_source]:
            raise ValueError("本次选择的主要结果程序和登记文件不一致，请重新确认程序版本。")
    issues = study_orr_primary_issues(base_source)
    if _has_embedded_clinical_rows(base_source):
        issues.append("主程序包含内嵌数据行。")
    if issues:
        raise ValueError("；".join(issues))
    test_source = is_test_source(base_source)
    if payload.get("primary_program_reviewed") is not True:
        raise ValueError("请先确认本轮主分析 SAS 的研究版本及其与 SAP 的对应关系。")

    common = payload.get("common")
    if not isinstance(common, dict):
        raise ValueError("缺少三方案共用的字段和规则确认配置。")
    for flag, label in (
        ("sap_confirmed", "三项敏感性分析规则"),
        ("population_confirmed", "FAS/IRC 疗效可评价集定义"),
        ("response_confirmed", "ORR、BOR 编码和缺失记录处理"),
        ("assessor_confirmed", "IRC 评估者字段和值"),
        ("cohort_confirmed", "Cohort 1 实际筛选值"),
    ):
        if common.get(flag) is not True:
            raise ValueError(f"请先依据本研究材料确认{label}。")

    analysis = analyze_sdtm_review(docs)
    rules_by_id = {str(rule.get("id")): rule for rule in analysis.get("rules", [])}
    rule_material = " ".join(
        str(doc.get("text", "")) for doc in docs
        if doc.get("role") in {"screened_rules", "report_methods"}
    )
    normalized_rule_material = re.sub(r"\s+", " ", rule_material).casefold()
    required_terms = ("lugano 2014", "cheson 2007", "sensitivity analysis", "efficacy evaluable set")
    if not all(term in normalized_rule_material for term in required_terms):
        raise ValueError("本轮规则材料中未能定位三方案所需的 Cheson、Lugano、敏感性分析和 IRC 疗效可评价集条款。")
    confirmed = payload.get("confirmed_rule_ids", [])
    if not isinstance(confirmed, list) or not all(isinstance(item, str) for item in confirmed):
        raise ValueError("已确认规则列表格式无效。")
    if not confirmed:
        raise ValueError("请先在规则审阅中确认本研究的敏感性分析方案条款。")
    if not set(confirmed).issubset(rules_by_id):
        raise ValueError("已确认规则不属于本轮材料，请重新核对。")
    variant_rule_ids = payload.get("variant_rule_ids", {})
    variant_quotes = payload.get("variant_evidence_quotes", {})
    if not isinstance(variant_rule_ids, dict) or not isinstance(variant_quotes, dict):
        raise ValueError("三种方案必须分别关联已确认规则及 SAP 原文引文。")
    evidence_by_variant: dict[str, dict[str, Any]] = {}
    for variant in VARIANTS:
        rule_id = variant_rule_ids.get(variant["id"])
        if not isinstance(rule_id, str) or rule_id not in confirmed:
            raise ValueError(f"方案 {variant['title']} 必须关联本轮已确认的具体方案规则。")
        rule = rules_by_id[rule_id]
        quote = str(variant_quotes.get(variant["id"]) or "").strip()
        normalized_quote = _normalize_quote(quote)
        population_term = "fas" if variant["population_flag"] == "FASFL" else "irc efficacy evaluable set"
        terms = ("orr", "irc", variant["criterion"].casefold(), population_term)
        if not all(re.search(r"\b" + re.escape(term) + r"\b", normalized_quote) for term in terms):
            raise ValueError(f"方案 {variant['title']} 的 SAP 引文必须同时明确包含 ORR、IRC、该评估标准和分析人群。")
        # A heading identifies the section, not the selected variant. Older
        # clients may bind the heading while supplying a separate exact quote.
        # Resolve it only to an independently confirmed bullet in the same file.
        if rule.get("name") == "敏感性分析" and normalized_quote not in _normalize_quote(rule["text"]):
            matches = [
                candidate for candidate in rules_by_id.values()
                if candidate["id"] in confirmed and candidate["name"] == "主要疗效与应答"
                and candidate["source"] == rule["source"]
                and candidate["source_sha256"] == rule["source_sha256"]
                and normalized_quote in _normalize_quote(candidate["text"])
            ]
            if len(matches) != 1:
                raise ValueError(f"请先在规则审阅中核对方案 {variant['title']} 的具体条款。")
            rule = matches[0]
            rule_id = rule["id"]
        if normalized_quote not in _normalize_quote(rule["text"]):
            raise ValueError(f"方案 {variant['title']} 的 SAP 引文无法在其关联的具体规则中回查。")
        sources = [
            doc for doc in docs if doc["role"] in {"screened_rules", "report_methods"}
            and doc["filename"] == rule["source"] and doc.get("sha256", "") == rule["source_sha256"]
        ]
        if len(sources) != 1:
            raise ValueError(f"方案 {variant['title']} 需唯一定位 SAP 来源和版本。")
        paragraph = _sensitivity_variant_evidence(sources).get(variant["id"])
        if not paragraph or normalized_quote not in _normalize_quote(paragraph["quote"]):
            raise ValueError(f"方案 {variant['title']} 的 SAP 引文无法在相应敏感性分析条款中定位。")
        evidence_by_variant[variant["id"]] = {
            "id": rule_id,
            "source": rule["source"],
            "source_sha256": rule["source_sha256"] or _sha(sources[0]["text"]),
            "location": rule["location"],
            "quote": quote,
        }
    if len({item["id"] for item in evidence_by_variant.values()}) != len(VARIANTS):
        raise ValueError("每项方案应关联一条不同的已确认规则。")
    if len({(item["source"], item["source_sha256"]) for item in evidence_by_variant.values()}) != 1:
        raise ValueError("三项方案须关联同一份 SAP 及其版本。")

    categories = study_orr_categories(base_source)
    subject = _sas_ident(common.get("subject_variable", "USUBJID"), "受试者编号字段")
    fields, parsed_defines = _define_fields(docs, {
        "ADSL": {"USUBJID", "FASFL", "IRCEVFL", "COHORT", subject,
                 _sas_ident(common.get("cohort_variable", "COHORT"), "队列字段")},
        "ADRS": {"USUBJID", "PARAMCD", "AVALC", "RSEVAL", "RSEVALID", "DTYPE", subject, *categories,
                 _sas_ident(common.get("assessor_variable", "RSEVAL"), "评估者字段"),
                 _sas_ident(common.get("assessor_id_variable", "RSEVALID"), "评估者标识字段"),
                 _sas_ident(common.get("derived_type_variable", "DTYPE"), "派生记录类型字段")},
    })

    tumor_config = payload.get("tumor_reduction")
    tumor_issues: list[str] = []
    if isinstance(tumor_config, dict) and tumor_config.get("confirmed") is True:
        tumor_required = _check_mapped_fields(
            fields,
            str(tumor_config.get("dataset", "ADTR")),
            [
                str(tumor_config.get("parameter_variable", "PARAMCD")),
                str(tumor_config.get("percent_change_variable", "PCHG")),
                str(tumor_config.get("visit_variable", "AVISIT")),
                str(tumor_config.get("date_variable", "ADT")),
                str(tumor_config.get("assessor_variable", "TREVAL")),
                str(tumor_config.get("assessor_id_variable", "TREVALID")),
                str(tumor_config.get("target_group_variable", "TRGRPID")),
                subject,
            ],
            "肿瘤缩小字段",
        )
        tumor_required += _check_mapped_fields(fields, "ADSL", [str(tumor_config.get("window_end_variable", ""))], "SAP 分析窗口字段") if tumor_config.get("window_end_variable") else ["ADSL 中尚未映射 SAP 规定的分析窗口终止日期"]
        if tumor_required:
            tumor_issues.extend(tumor_required)
            tumor_config = None

    results = []
    for variant in VARIANTS:
        evidence = evidence_by_variant[variant["id"]]
        variant_common = {**common, "rule_location": evidence["location"]}
        # Use the same filters for the SAS program and the reviewer's change summary.
        variant_categories = dict(categories)
        if "PARCAT2" in variant_categories:
            variant_categories["PARCAT2"] = variant["criterion"]
        code, blockers = _variant_program(
            variant, variant_common, base_sha, evidence["id"],
            tumor_config if variant["tumor_outputs"] else None,
            test_source=test_source,
            categories=variant_categories,
        )
        if variant["tumor_outputs"] and tumor_issues:
            blockers.extend(tumor_issues)
        results.append({
            **variant,
            "outputs": ["ORR", "BOR"] if blockers else variant["outputs"],
            "pending_outputs": variant["outputs"][2:] if blockers else [],
            "program": code,
            "program_sha256": _sha(code),
            "base_program_sha256": base_sha,
            "rule": evidence,
            "diff_summary": [
                f"分析集：ADSL.{variant['population_flag']}={str(common.get('population_flag_value', 'Y')).strip()}，并筛选已确认的 Cohort 1。",
                f"响应数据：ADRS.PARAMCD={variant['bor_paramcd']}（BOR）和 {variant['orr_paramcd']}（ORR）。",
                f"评估口径：IRC {variant['criterion']}，使用已确认的 RSEVAL/RSEVALID 派生记录。",
            ] + [
                (f"ADRS.{key} 沿用主分析的取值 {value}。"
                 if categories[key] == value else
                 f"ADRS.{key} 从主分析的 {categories[key]} 改为 {value}。")
                for key, value in variant_categories.items()
            ] + (["额外输出：靶病灶最大百分比缩小、逐访视描述统计和 waterfall 图候选。"] if variant["tumor_outputs"] and tumor_config else []),
            "status": "候选源码已生成，待独立审阅" if not blockers else "部分候选已生成，存在待补输出",
            "blockers": blockers,
            "static_checks": [
                "ADSL 人群作为左表，ORR 记录缺失时保留在分母并按非应答处理。",
                "程序设置 subject-level 重复记录保护，遇到重复时中止而不任意去重。",
                "ORR 使用 Beta 分位数计算 Clopper–Pearson 双侧 95% CI，显式处理零应答和全部应答。",
                "代码只引用确认的 ADSL/ADRS 字段映射，不读取或执行患者数据。",
            ] + (["方案1肿瘤缩小已按确认的 ADTR 字段与分析窗口生成候选。"] if variant["tumor_outputs"] and tumor_config else []),
            "execution": "未运行；本接口不连接患者级 ADaM 数据，也不执行 SAS。",
            "validation": "未验证；需在获批 SAS 环境运行并由独立人员复核。",
        })

    snapshot_materials = sorted(
        (doc.get("filename", ""), doc.get("role", ""), str(doc.get("sha256") or _sha(doc.get("text", "")))) for doc in docs
    )
    snapshot_basis = json.dumps({
        "base_sha": base_sha, "reference": primary_reference, "evidence": evidence_by_variant,
        "materials": snapshot_materials, "common": common, "tumor": tumor_config,
        "programs": [item["program_sha256"] for item in results],
    }, sort_keys=True, ensure_ascii=False)
    return {
        "status": "generated_with_blockers" if any(item["blockers"] for item in results) else "candidate_programs_generated",
        "test_source": test_source,
        "snapshot_id": "study-sens-" + _sha(snapshot_basis)[:16],
        "base_program_sha256": base_sha,
        "primary_program_reference": primary_reference,
        "primary_program_relationship": "源码版本已绑定。每份独立候选程序按已核对的设置汇总已有 ADaM 记录，主程序仅作版本追溯。",
        "materials": [{"filename": name, "role": role, "sha256": digest} for name, role, digest in snapshot_materials],
        "confirmed_rule_ids": sorted({item["id"] for item in evidence_by_variant.values()}),
        "define_versions": [{"filename": item["filename"], "metadata_version": item["metadata_version"]} for item in parsed_defines],
        "programs": results,
        "execution": "所有程序均未运行。",
        "validation": "所有结果均未验证。",
        "note": ("这是合成材料流程测试。程序仅验证上传、规则确认和候选生成链路，不能表示真实研究程序或结果已经完成。"
                 if test_source else "") + "生成器已实现三方案 ORR/BOR 候选。方案1的靶病灶缩小输出只有在 ADTR 字段和覆盖 SAP 全部停止条件的分析窗口终止日期均经确认后才会加入。主分析 SAS 仅用于版本绑定和追溯。",
    }
