/**
 * @typedef {Object} RiskAssessment
 * @property {string[]} risk_flags Sorted, deduplicated risk flag identifiers.
 * @property {boolean} review_required True when at least one risk flag matched.
 */

/**
 * Risk rules ordered by deterministic output priority. Patterns are applied
 * case-insensitively to the full document text (title plus body).
 */
export const RISK_RULES = [
  {
    flag: 'guaranteed_win',
    label: '保证中奖/稳赢承诺',
    pattern: /必中|必赢|必开|稳赢|穩贏|稳贏|包中|永远(?:不会|不)输|100\s*%|百分之百/gi,
  },
  {
    flag: 'guaranteed_profit',
    label: '保证收益/回本承诺',
    pattern: /稳赚|穩賺|稳掙|稳挣|包赚|包賺|包赔|包賠|稳赚不赔|稳赚钱|天天都盈利|轻松上岸|回本|翻倍/gi,
  },
  {
    flag: 'mentor_recruitment',
    label: '导师带单/带赚导流',
    pattern: /带赚|帶賺|带回本|带回血|单带|單帶|导师计划|導師計劃|导师精准|金牌导师|一对一为您服务|老师会?一对一/gi,
  },
  {
    flag: 'deposit_incentive',
    label: '充值返利/代理返佣诱导',
    pattern: /首存|存款\d*送|存款笔笔赠送|充值最高返利|返佣|代理抽成|注册即可|点击开户|点击注册/gi,
  },
  {
    flag: 'lottery_promotion',
    label: '私彩/博彩平台推广',
    pattern: /快\s*3|大小单双|大小與双单|和值|倍投|购彩|投注|赔率|彩票平台|返水/gi,
  },
];

/** Keywords that explicitly require review per the archive policy. */
export const REVIEW_KEYWORDS = ['必中', '稳赚', '带赚'];

/**
 * Assess a document's text for high-risk promotional claims.
 *
 * @param {string} text Document title and/or body text.
 * @returns {RiskAssessment}
 */
export function assessRisk(text) {
  if (typeof text !== 'string') {
    throw new TypeError('Risk assessment expects a string');
  }
  const normalized = text.normalize('NFC');
  const flags = [];
  for (const rule of RISK_RULES) {
    rule.pattern.lastIndex = 0;
    if (rule.pattern.test(normalized)) {
      flags.push(rule.flag);
    }
  }
  return {
    risk_flags: flags,
    review_required: flags.length > 0,
  };
}

/**
 * Convenience check for the mandatory review keywords.
 * @param {string} text
 * @returns {boolean}
 */
export function hasReviewKeyword(text) {
  if (typeof text !== 'string') {
    throw new TypeError('Keyword check expects a string');
  }
  return REVIEW_KEYWORDS.some((keyword) => text.includes(keyword));
}
