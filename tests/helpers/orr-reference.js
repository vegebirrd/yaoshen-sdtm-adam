/* Offline test-only cross-check of the ORR/BOR summaries in this study's three
   generated variants. No network, storage, patient data or SAS execution. */
async function zhCheckOrrLocally(files, common, programs) {
  const columns = {
    ADSL: ['USUBJID', 'FASFL', 'IRCEVFL', 'COHORT'],
    ADRS: ['USUBJID', 'PARAMCD', 'AVALC', 'RSEVAL', 'RSEVALID', 'DTYPE', 'PARCAT1', 'PARCAT2']
  };
  const criteria = new Map([['ORR07', 'Cheson 2007'], ['ORR14', 'Lugano 2014']]);
  const population = {FASFL: 'FAS', IRCEVFL: 'IRC 疗效可评价集'};
  const specs = [{
    population_flag: 'FASFL', orr_paramcd: 'ORR07', bor_paramcd: 'BESTOR07', criterion: 'Cheson 2007'
  }];
  if (!Array.isArray(programs) || programs.length !== 3) throw new Error('请先生成本轮三项 ORR/BOR 方案。');
  for (const spec of programs) {
    if (!spec || !criteria.has(spec.orr_paramcd) || criteria.get(spec.orr_paramcd) !== spec.criterion ||
        spec.bor_paramcd !== 'BESTOR' + spec.orr_paramcd.slice(-2) || !Object.hasOwn(population, spec.population_flag) ||
        specs.some(s => s.population_flag === spec.population_flag && s.orr_paramcd === spec.orr_paramcd)) {
      throw new Error('三项方案中的分析集、评估标准和 ORR/BOR 参数不匹配或重复。');
    }
    specs.push(spec);
  }
  const {cohort_value: cohort, assessor_value: assessor, assessor_id_value: assessorId,
    derived_type_value: derived, response_yes_value: yes, population_flag_value: included = 'Y'} = common || {};
  if (![cohort, assessor, assessorId, derived, yes].every(value => typeof value === 'string' && value.trim())) {
    throw new Error('请填写队列、评估者、评估者标识、派生类型和应答值。');
  }
  const no = new Map([['是', '否'], ['Y', 'N'], ['1', '0']]).get(yes);
  if (included !== 'Y' || !no) throw new Error('本地核算要求分析集标志为 Y，应答值为 是、Y 或 1。');

  // These short code fields cannot contain line breaks. Allow quoted commas
  // and doubled quotes, but reject malformed CSV and unknown columns.
  function cells(line, lineNumber) {
    const pattern = /(?:"((?:[^"]|"")*)"|([^",]*)),/y;
    const result = [];
    const input = line + ',';
    while (pattern.lastIndex < input.length) {
      const match = pattern.exec(input);
      if (!match || result.length >= 8) throw new Error('CSV 第 ' + lineNumber + ' 行引号或列数有误。');
      const value = (match[1] === undefined ? match[2] : match[1].replace(/""/g, '"')).trim();
      if (value.length > 120 || value.includes('\0')) throw new Error('CSV 第 ' + lineNumber + ' 行编码值过长或无效。');
      result.push(value);
    }
    return result;
  }

  const input = Array.from(files || []);
  if (input.length !== 2) throw new Error('请同时选择虚构的 ADSL 和 ADRS 两份 CSV。');
  const tables = {};
  for (const file of input) {
    if (!/\.csv$/i.test(file.name) || !file.size || file.size > 1000000) {
      throw new Error('请仅选择非空的 CSV，每份不超过 1 MB。');
    }
    let text;
    try {
      text = new TextDecoder('utf-8', {fatal: true}).decode(await file.arrayBuffer());
    } catch {
      throw new Error('无法读取文件，请将两份 CSV 保存为 UTF-8 编码。');
    }
    const lines = text.trimEnd().split(/\r\n|\n|\r/);
    const header = cells(lines[0], 1).map(field => field.toUpperCase());
    const table = Object.keys(columns).find(key => columns[key].length === header.length &&
      columns[key].every(field => header.includes(field)));
    if (!table || tables[table]) throw new Error('需各一份 ADSL 与 ADRS，表头不得缺列、重名或包含额外字段。');
    const limit = table === 'ADSL' ? 2000 : 10000;
    if (lines.length < 2) throw new Error(table + ' 没有数据行。');
    if (lines.length > limit + 1) throw new Error(table + ' 超过 ' + limit + ' 行上限。');
    tables[table] = lines.slice(1).map((line, i) => {
      const values = cells(line, i + 2);
      if (values.length !== header.length) throw new Error(table + ' 第 ' + (i + 2) + ' 行为空或列数错误。');
      const row = Object.fromEntries(header.map((key, j) => [key, values[j]]));
      if (!/^SYN-[A-Za-z0-9][A-Za-z0-9-]{0,29}$/.test(row.USUBJID)) {
        throw new Error(table + ' 第 ' + (i + 2) + ' 行必须使用 SYN- 开头的虚构编号。');
      }
      return row;
    });
  }

  const subjects = new Map();
  for (const row of tables.ADSL) {
    if (subjects.has(row.USUBJID)) throw new Error('ADSL 存在重复编号，每人只允许一行。');
    if (!row.COHORT || !['Y', 'N'].includes(row.FASFL) || !['Y', 'N'].includes(row.IRCEVFL) ||
        (row.IRCEVFL === 'Y' && row.FASFL !== 'Y')) {
      throw new Error('请核对 ADSL 队列和 Y/N 标志，IRC 疗效可评价集必须包含于 FAS。');
    }
    subjects.set(row.USUBJID, row);
  }
  const selected = tables.ADSL.filter(row => row.COHORT === cohort);
  if (!selected.length) throw new Error('ADSL 中未找到所填的 COHORT，请核对队列取值。');

  const results = new Map();
  for (const row of tables.ADRS) {
    if (!subjects.has(row.USUBJID)) throw new Error('ADRS 存在 ADSL 中找不到的编号。');
    if (!/^(?:BESTOR|ORR)(?:07|14)$/.test(row.PARAMCD)) throw new Error('ADRS 参数应为 ORR07、BESTOR07、ORR14、BESTOR14。');
    const isBor = row.PARAMCD.startsWith('BEST');
    if (!(isBor ? ['CR', 'PR', 'SD', 'PD', 'NE', ''] : [yes, no, '']).includes(row.AVALC)) {
      throw new Error('请核对 ADRS 的 ORR 应答编码及 BOR 分类值，缺失请保留空单元格。');
    }
    if (row.RSEVAL !== assessor || row.RSEVALID !== assessorId || row.DTYPE !== derived) continue;
    if (row.PARCAT1 !== 'IRC肿瘤评估结果' || row.PARCAT2 !== criteria.get('ORR' + row.PARAMCD.slice(-2))) {
      throw new Error('ADRS 的 PARCAT1 或 PARCAT2 与 IRC 评估和参数标准不一致。');
    }
    const key = row.USUBJID + ':' + row.PARAMCD;
    if (results.has(key)) throw new Error('ADRS 存在同一编号和参数的重复评估记录，未自动去重。');
    results.set(key, row.AVALC);
  }

  // Lower Clopper–Pearson limit solves P(X >= k) = .025. On [0, k/n]
  // the upper-tail probabilities decrease from k onwards, so compute the
  // first mass in log space and accumulate subsequent masses by ratios.
  function lowerLimit(k, n) {
    if (!k) return 0;
    if (k === n) return Math.exp(Math.log(0.025) / n);
    let logChoose = 0;
    for (let i = 1; i <= Math.min(k, n - k); i++) logChoose += Math.log((n - i + 1) / i);
    let low = 0, high = k / n;
    for (let step = 0; step < 55; step++) {
      const p = (low + high) / 2;
      let term = Math.exp(logChoose + k * Math.log(p) + (n - k) * Math.log1p(-p));
      let tail = term;
      for (let j = k; j < n && term > tail * Number.EPSILON; j++) {
        term *= (n - j) / (j + 1) * p / (1 - p);
        tail += term;
      }
      if (tail < 0.025) low = p;
      else high = p;
    }
    return (low + high) / 2;
  }

  const analyses = specs.map((spec, i) => {
    const members = selected.filter(row => row[spec.population_flag] === included);
    const n = members.length;
    const counts = {CR: 0, PR: 0, SD: 0, PD: 0, NE: 0, Missing: 0};
    let responders = 0, missing = 0;
    for (const {USUBJID} of members) {
      const orr = results.get(USUBJID + ':' + spec.orr_paramcd);
      const bor = results.get(USUBJID + ':' + spec.bor_paramcd) || 'Missing';
      if ((orr === yes) !== (bor === 'CR' || bor === 'PR')) {
        throw new Error(spec.criterion + ' 的 ORR 与 BOR 不一致，请核对 CR、PR 的应答标志。');
      }
      counts[bor]++;
      if (orr === yes) responders++;
      if (!orr) missing++;
    }
    if (n && missing === n) {
      throw new Error(spec.criterion + ' ' + population[spec.population_flag] +
        ' 未找到有效 ORR 值，请核对参数、评估者、标识和派生类型。');
    }
    return {
      analysis: i ? '敏感性分析 ' + i : '主要分析', criteria: spec.criterion,
      population: population[spec.population_flag], population_flag: spec.population_flag,
      denominator: n, responders, orr_percent: n ? 100 * responders / n : null,
      ci_lower_percent: n ? 100 * lowerLimit(responders, n) : null,
      ci_upper_percent: n ? 100 * (1 - lowerLimit(n - responders, n)) : null,
      missing_orr_records: missing, bor_counts: counts, data_warnings: [],
      status: n ? '已按虚构 CSV 在本机核算' : 'N=0，比例和置信区间不可计算'
    };
  });
  const primary = analyses[0];
  for (const row of analyses) {
    const comparable = row.denominator && primary.denominator;
    row.difference_from_primary_pp = comparable ? row.orr_percent - primary.orr_percent : null;
    row.ci_overlaps_primary = comparable ? row.ci_lower_percent <= primary.ci_upper_percent &&
      row.ci_upper_percent >= primary.ci_lower_percent : null;
  }
  return analyses;
}

if (typeof module !== 'undefined' && module.exports) module.exports = zhCheckOrrLocally;
