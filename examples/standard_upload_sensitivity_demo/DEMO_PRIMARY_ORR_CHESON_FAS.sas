/*
ZHIHANG_WORKFLOW_DEMO_ONLY
SYNTHETIC TEST FIXTURE - NOT AN APPLICANT PROGRAM

Purpose
  Test the ordinary Zhihang upload -> SAP review -> central validation workflow.
  It is shaped from the current study SAP and ADaM metadata/source definitions.

Scope
  Illustrates the primary ORR definition in SAP 5.2.8.1: IRC, Cheson 2007, FAS.
  Uses candidate source values ADSL.COHORT='EZH2突变R/R FL患者',
  ADRS.PARAMCD=ORR07/BESTOR07,
  RSEVAL='独立评估者', RSEVALID='肿瘤学家', DTYPE='派生', and ORR AVALC='是'.
  It contains no patient rows. No real ADaM data were used to write this fixture.

Limitations
  This fixture is intentionally stopped before any SAS statement can run.
  It is not a complete or approved primary-analysis program. Target-lesion
  outputs, table formatting, macro dependencies and study-specific execution
  paths remain outside this workflow fixture. Generated sensitivity programs
  are independent candidates and do not execute or rewrite this file.
*/

%put ERROR: DEMONSTRATION FIXTURE ONLY. Do not execute as a study program.;
%abort cancel;

/* The following statements are illustrative source text for upload and review. */
libname adam "&ADAM_PATH";

/* Primary analysis population in SAP 5.2.8.1, restricted to Cohort 1. */
data work._demo_primary_fas;
  set adam.adsl;
  where upcase(strip(FASFL))='Y'
    and strip(COHORT)='EZH2突变R/R FL患者';
  keep USUBJID;
run;

/* The applicant derivation source creates BESTOR07 and ORR07 for IRC/Cheson 2007. */
proc sql;
  create table work._demo_primary_orr as
  select p.USUBJID,
         b.AVALC as BOR length=80,
         o.AVALC as ORR length=8
  from work._demo_primary_fas as p
  left join adam.adrs as b
    on p.USUBJID=b.USUBJID
   and upcase(strip(b.PARAMCD))='BESTOR07'
   and strip(b.RSEVAL)='独立评估者'
   and strip(b.RSEVALID)='肿瘤学家'
   and strip(b.DTYPE)='派生'
  left join adam.adrs as o
    on p.USUBJID=o.USUBJID
   and upcase(strip(o.PARAMCD))='ORR07'
   and strip(o.RSEVAL)='独立评估者'
   and strip(o.RSEVALID)='肿瘤学家'
   and strip(o.DTYPE)='派生';
quit;

/* BOR categories and ORR exact 95% CI are required by SAP. */
proc freq data=work._demo_primary_orr;
  tables BOR / missing;
  tables ORR / binomial(level='是' cl=exact alpha=0.05);
run;

/* Additional target-lesion reductions required by SAP are not implemented here. */
