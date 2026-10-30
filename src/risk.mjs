/**
 * @typedef {Object} RiskAssessment
 * @property {string[]} risk_flags Sorted, deduplicated risk flag identifiers.
 * @property {boolean} review_required True when at least one risk flag matched.
 */

/**
 * Risk rules ordered by deterministic output priority. Patterns are applied
 * case-insensitively to the full document text (title plus body).
 */
