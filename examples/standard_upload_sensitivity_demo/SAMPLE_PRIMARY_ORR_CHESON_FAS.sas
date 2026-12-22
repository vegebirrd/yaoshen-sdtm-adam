/*
  ZHIHANG_WORKFLOW_DEMO_ONLY
  仅供软件流程测试。非申请人交付，未经 SAS 运行或统计验证。
  Scope: Cohort 1, IRC, Cheson 2007, ORR and BOR summaries only.
  SAP 4.2.1 and 5.2.8–5.2.8.1. The input population is selected once.
  Both summaries share that population, including subjects without a response.
  Target-lesion analyses, listings, subgroup reports and plots are out of scope.
  Input: preassigned ADAM library, ADSL and ADRS. UTF-8 session required.
  No subject records, study results or clinical data paths are supplied.
*/

%macro sample_irc_summary;
  %local n nkeys njoined invalid observed;
  %if %sysfunc(exist(ADAM.ADSL))=0 or %sysfunc(exist(ADAM.ADRS))=0 %then %do;
    %put ERROR: Assign ADAM with the required ADSL and ADRS before running.;
    %return;
  %end;

  /* Cohort 1 and population flags from the ADSL derivation. */
  data work._sample_cohort;
    set ADAM.ADSL(keep=USUBJID COHORT FASFL IRCEVFL);
    where COHORT='EZH2突变R/R FL患者';
  run;
  %if &syserr > 4 %then %return;

  data work._sample_population;
    set work._sample_cohort;
    where FASFL='Y';
    keep USUBJID;
  run;
  %if &syserr > 4 %then %return;

  proc sql noprint;
    select count(*), count(distinct USUBJID)
      into :n trimmed, :nkeys trimmed
      from work._sample_population;
  quit;
  %if &sqlrc ne 0 %then %return;
  %if &n=0 or &n ne &nkeys %then %do;
    %put ERROR: Empty population or missing or duplicate ADSL subject identifier.;
    %return;
  %end;

  /* Restrict to derived IRC records. The same parameter codes may also
     occur for investigator assessments, which are excluded here. */
  proc sql noprint;
    create table work._sample_irc as
      select USUBJID, PARAMCD, AVALC
      from ADAM.ADRS
      where PARAMCD in ('BESTOR07','ORR07')
        and PARCAT1='IRC肿瘤评估结果' and PARCAT2='Cheson 2007'
        and RSEVAL='独立评估者' and RSEVALID='肿瘤学家' and DTYPE='派生';

    create table work._sample_joined as
      select p.USUBJID, b.AVALC as bor_raw, o.AVALC as orr_raw
      from work._sample_population as p
      left join work._sample_irc as b
        on p.USUBJID=b.USUBJID and b.PARAMCD='BESTOR07'
      left join work._sample_irc as o
        on p.USUBJID=o.USUBJID and o.PARAMCD='ORR07';

    select count(*), count(orr_raw)
      into :njoined trimmed, :observed trimmed
      from work._sample_joined;
  quit;
  %if &sqlrc ne 0 %then %return;
  /* Both joins retain all population subjects. Extra rows mean that an
     eligible subject has more than one selected record for a parameter. */
  %if &njoined ne &n or &observed=0 %then %do;
    %put ERROR: Check duplicate response records or absent ORR values and filters.;
    %return;
  %end;

  data work._sample_subject;
    set work._sample_joined;
    length bor $7;
    issue=0;
    if missing(bor_raw) then bor='Missing';
    else if strip(bor_raw) in ('CR','PR','SD','PD','NE') then bor=strip(bor_raw);
    else if strip(bor_raw) in ('不可测量','不可用（未报告/未进行）','不可评估',
                               '不存在','不明确','未查') then bor='NE';
    else issue=1;
    /* A response requires CR or PR. Count all population subjects in N,
       and stop on conflicting or unrecognized derived response values. */
    response=(bor in ('CR','PR'));
    if not missing(orr_raw) and strip(orr_raw) not in ('是','否') then issue=1;
    if response ne (strip(orr_raw)='是') then issue=1;
    keep bor response issue;
  run;
  %if &syserr > 4 %then %return;
  proc sql noprint;
    select sum(issue) into :invalid trimmed from work._sample_subject;
  quit;
  %if &sqlrc ne 0 %then %return;
  %if &invalid ne 0 %then %do;
    %put ERROR: Review inconsistent BOR and ORR or unexpected response codes.;
    %return;
  %end;

  data work.sample_orr(keep=responders denominator orr lower95 upper95)
       work.sample_bor(keep=category frequency denominator proportion);
    length category $7;
    array levels[6] $7 _temporary_ ('CR' 'PR' 'SD' 'PD' 'NE' 'Missing');
    array counts[6] _temporary_ (0 0 0 0 0 0);
    set work._sample_subject end=lastrow;
    denominator+1;
    responders+response;
    do i=1 to dim(levels);
      if bor=levels[i] then counts[i]=counts[i]+1;
    end;
    if lastrow then do;
      orr=responders/denominator;
      /* Two-sided 95% Clopper-Pearson exact interval, including both extremes. */
      if responders=0 then lower95=0;
      else lower95=quantile('BETA',0.025,responders,denominator-responders+1);
      if responders=denominator then upper95=1;
      else upper95=quantile('BETA',0.975,responders+1,denominator-responders);
      output work.sample_orr;
      do i=1 to dim(levels);
        category=levels[i];
        frequency=counts[i];
        proportion=frequency/denominator;
        output work.sample_bor;
      end;
    end;
    format orr lower95 upper95 proportion percent9.2;
  run;
  %if &syserr > 4 %then %return;
  title 'Software test only - Cohort 1 - IRC Cheson 2007 - ORR and exact 95% CI';
  proc print data=work.sample_orr noobs; run;
  title 'Software test only - Cohort 1 - IRC Cheson 2007 - BOR';
  proc print data=work.sample_bor noobs; run;
  title;
%mend sample_irc_summary;

%sample_irc_summary;
