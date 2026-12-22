// Run with: node --test tests/test_orr_check.js (Node 20+ for browser File).
const test = require('node:test');
const assert = require('node:assert/strict');
const check = require('./helpers/orr-reference.js');

const common = {
  cohort_value: '队列1', assessor_value: '独立评估者', assessor_id_value: '肿瘤学家',
  derived_type_value: '派生', response_yes_value: '是', population_flag_value: 'Y'
};
const programs = [
  {population_flag: 'FASFL', orr_paramcd: 'ORR14', bor_paramcd: 'BESTOR14', criterion: 'Lugano 2014'},
  {population_flag: 'IRCEVFL', orr_paramcd: 'ORR07', bor_paramcd: 'BESTOR07', criterion: 'Cheson 2007'},
  {population_flag: 'IRCEVFL', orr_paramcd: 'ORR14', bor_paramcd: 'BESTOR14', criterion: 'Lugano 2014'}
];
const adslHeader = 'USUBJID,FASFL,IRCEVFL,COHORT';
const adrsHeader = 'USUBJID,PARAMCD,AVALC,RSEVAL,RSEVALID,DTYPE,PARCAT1,PARCAT2';
const csv = text => new File([text], 'local.csv');
const close = (a, b) => assert.ok(Math.abs(a - b) < 1e-9, String(a) + ' differs from ' + b);

function fixture(cheson, lugano = cheson, evaluable = cheson.length) {
  const adsl = [adslHeader], adrs = [adrsHeader];
  for (const [i, bor] of cheson.entries()) {
    const id = 'SYN-' + (i + 1);
    adsl.push([id, 'Y', i < evaluable ? 'Y' : 'N', common.cohort_value].join(','));
    for (const [suffix, criterion, response] of [['07', 'Cheson 2007', bor], ['14', 'Lugano 2014', lugano[i]]]) {
      if (response === null) continue;
      const observed = !response ? '' : (['CR', 'PR'].includes(response) ? '是' : '否');
      const tags = '独立评估者,肿瘤学家,派生,IRC肿瘤评估结果,' + criterion;
      adrs.push([id, 'ORR' + suffix, observed, tags].join(','), [id, 'BESTOR' + suffix, response, tags].join(','));
    }
  }
  return [adsl.join('\n'), adrs.join('\n')];
}

test('four analyses use their own denominator and preserve missing records', async () => {
  const [a, b] = fixture(['CR', 'PR', 'PR', 'SD', 'PD', 'NE', '', null],
                          ['CR', 'PR', 'PR', 'PR', 'PD', 'NE', '', null], 6);
  const rows = await check([csv(b), csv(a)], common, programs);
  assert.deepEqual(rows.map(row => [row.responders, row.denominator, row.missing_orr_records]),
    [[3, 8, 2], [4, 8, 2], [3, 6, 0], [4, 6, 0]]);
  assert.deepEqual(rows[0].bor_counts, {CR: 1, PR: 2, SD: 1, PD: 1, NE: 1, Missing: 2});
  assert.deepEqual(rows[3].bor_counts, {CR: 1, PR: 3, SD: 0, PD: 1, NE: 1, Missing: 0});
  const expected = [[8.52334141372535, 75.51367836334484], [15.7012770487058, 84.2987229512942],
    [11.8117248757025, 88.18827512429748], [22.2778095503512, 95.67281317072582]];
  rows.forEach((row, i) => {
    close(row.ci_lower_percent, expected[i][0]);
    close(row.ci_upper_percent, expected[i][1]);
  });
  close(rows[3].difference_from_primary_pp, 29.16666666666667);
  assert.ok(!JSON.stringify(rows).includes('SYN-'));
});

test('zero responders, all responders and empty populations give distinct results', async () => {
  const rows = await check(fixture(['SD'], ['CR'], 0).map(csv), common, programs);
  assert.equal(rows[0].orr_percent, 0);
  assert.equal(rows[0].ci_lower_percent, 0);
  close(rows[0].ci_upper_percent, 97.5);
  assert.equal(rows[1].orr_percent, 100);
  close(rows[1].ci_lower_percent, 2.5);
  assert.equal(rows[1].ci_upper_percent, 100);
  for (const row of rows.slice(2)) {
    assert.equal(row.denominator, 0);
    assert.equal(row.orr_percent, null);
    assert.equal(row.ci_lower_percent, null);
    assert.equal(row.ci_upper_percent, null);
    assert.equal(row.difference_from_primary_pp, null);
  }
});

test('Clopper–Pearson remains accurate at the 2,000 subject limit', async () => {
  const cheson = Array.from({length: 2000}, (_, i) => i < 1000 ? 'PR' : 'NE');
  const lugano = ['PR', ...Array(1999).fill('SD')];
  const [first, second] = await check(fixture(cheson, lugano).map(csv), common, programs);
  // Independent 65-digit decimal binomial-tail inversion.
  close(first.ci_lower_percent, 47.78505542311097);
  close(first.ci_upper_percent, 52.21494457688903);
  close(second.ci_lower_percent, 0.001265882386855789);
  close(second.ci_upper_percent, 0.278263983465895);
});

test('local CSV uses headers, accepts UTF-8 BOM, CRLF and quoted commas, filters cohort and evaluator', async () => {
  const [, b] = fixture(['CR', 'NE']);
  const a = '\uFEFFCOHORT,IRCEVFL,FASFL,USUBJID\r\n"1,2",Y,Y,SYN-1\r\n3,Y,Y,SYN-2\r\n';
  const files = {0: csv(a), 1: csv(b + '\n' + b.split('\n')[1].replace('独立评估者', '研究者')), length: 2};
  const rows = await check(files, {...common, cohort_value: '1,2'}, programs);
  assert.equal(rows[0].denominator, 1);
  assert.equal(rows[0].responders, 1);
});

test('rejects invalid CSV, additional columns, real-looking IDs and size overflows', async () => {
  const [a, b] = fixture(['PR']);
  const reject = (text, match) => assert.rejects(check([csv(text), csv(b)], common, programs), match);
  await assert.rejects(check([csv(a)], common, programs), /同时选择/);
  await reject('', /非空/);
  await reject(adslHeader, /数据行/);
  await reject(b, /表头/);
  await reject(a.replace('FASFL', 'NAME'), /表头/);
  await reject(a.replace('FASFL', 'FASFL,TRTP'), /表头/);
  await reject(a.replace('SYN-1', '12345'), /SYN-/);
  await reject(a.replace('SYN-1', '"SYN-1'), /引号/);
  await reject(a + ',extra', /列数/);
  await reject(a + '\nSYN-1,Y,Y,1', /重复/);
  await reject(a + '\nSYN-2,N,Y,1', /分析集|可评价集/);
  await reject(a + '\nSYN-2,A,Y,1', /标志/);
  await reject(a + '\nSYN-2,Y,Y,1'.repeat(2000), /2000/);
  await reject('x'.repeat(1000001), /1 MB/);
  await reject(new Uint8Array([0xff, 0xfe, 0xfa]), /UTF-8/);
});

test('invalid outcomes, duplicate assessments and mismatched codes or filters cannot become spurious rates', async () => {
  const [a, b] = fixture(['PR']);
  const reject = (text, match) => assert.rejects(check([csv(a), csv(text)], common, programs), match);
  await reject(b.replace('SYN-1', 'SYN-2'), /找不到/);
  await reject(b.replace('ORR07', 'ORR17'), /参数/);
  await reject(b.replace('PR', 'UNKNOWN'), /分类/);
  await reject(b.replace('是', '否'), /ORR 与 BOR/);
  await reject(b.replace('Cheson 2007', 'Lugano 2014'), /PARCAT2/);
  await reject(b + '\n' + b.split('\n')[1], /重复/);
  await reject(b.replaceAll('独立评估者', '研究者'), /未找到有效 ORR/);
  await reject(b.replaceAll('是', '').replaceAll('PR', ''), /未找到有效 ORR/);
  await assert.rejects(check([csv(a), csv(b)], {...common, cohort_value: '其他'}, programs), /COHORT/);
  await assert.rejects(check([csv(a), csv(b)], common, [programs[1], programs[1], programs[2]]), /方案/);
});
