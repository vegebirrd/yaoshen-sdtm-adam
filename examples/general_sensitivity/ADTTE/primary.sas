/* TTE-FLAG | SOFTWARE TEST ONLY | 仅供软件流程测试。
   假定已分配 ADAM 库，每人一行。两套标志均完整且共享同一观察日期。 */
proc lifetest data=adam.adtte method=km plots=none;
  where FASFL='Y' and PARAMCD='TTE01';
  time AVAL*CNSR(1);
  strata TRT01P;
run;
