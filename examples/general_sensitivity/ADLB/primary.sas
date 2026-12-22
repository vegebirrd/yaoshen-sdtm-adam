/* LAB-VISIT | SOFTWARE TEST ONLY | 仅供软件流程测试。
   假定已分配 ADAM 库，每人每周最多一条入选记录，ALT 单位为 U/L。 */
data work.alt_summary_input;
  set adam.adlb;
  where AVISITN=12;
  if SAFFL='Y' and PARAMCD='ALT' and not missing(AVAL);
run;

proc means data=work.alt_summary_input n mean std nway;
  class TRT01A;
  var AVAL;
run;
