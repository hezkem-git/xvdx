import { createHash } from 'node:crypto';

/**
 * @typedef {Object} ParsedFilename
 * @property {string} filename Original basename.
 * @property {string} stem Filename without the `.md` extension.
 * @property {number} year Four-digit archive year.
 * @property {string} title Document title parsed from the filename.
 * @property {string} source Publication/source name parsed from the filename.
 * @property {string} delimiter Delimiter used between title and source.
 * @property {string} id Deterministic document identifier.
 */

/** Errors raised while parsing an archive filename. */
export class FilenameParseError extends Error {
  /**
   * @param {string} code Machine-readable error code.
   * @param {string} message Human-readable description.
   * @param {string} filename Offending filename.
   */
  constructor(code, message, filename) {
    super(`${message} (filename: ${filename})`);
    this.name = 'FilenameParseError';
    this.code = code;
    this.filename = filename;
  }
}

export const YEAR_MIN = 1900;
export const YEAR_MAX = 2100;

/** Delimiter priority: double hyphen/dash runs, full-width or ASCII vertical bar, colon. */
const DELIMITER_PATTERNS = [
  { name: 'double-hyphen', pattern: /[-—–]{2,}/g },
  { name: 'vertical-bar', pattern: /[｜|]/g },
  { name: 'colon', pattern: /[：:]/g },
];

const LEADING_NOISE = /^[\s\-—–｜|:：_]+/;
const TRAILING_NOISE = /[\s\-—–｜|:：_]+$/;
const CONTROL_CHARS = /[\u0000-\u001f\u007f]/;

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isMarkdownFilename(value) {
  return typeof value === 'string' && /\.md$/i.test(value) && !/[\\/]/.test(value);
}

/**
 * Find the rightmost match of a global regular expression.
 * @param {string} text
 * @param {RegExp} pattern
 * @returns {RegExpExecArray | null}
 */
function findRightmost(text, pattern) {
  const re = new RegExp(pattern.source, pattern.flags.includes('g') ? pattern.flags : `${pattern.flags}g`);
  let last = null;
  let match;
  while ((match = re.exec(text)) !== null) {
    last = match;
    if (match[0].length === 0) re.lastIndex += 1;
  }
  return last;
}

/**
 * @param {string} text
 * @returns {string}
 */
function cleanSegment(text) {
  return text.replace(LEADING_NOISE, '').replace(TRAILING_NOISE, '').replace(/\s+/g, ' ').trim();
}

/**
 * Build a stable, filesystem/YAML-safe document identifier from the year and stem.
 * @param {number} year
 * @param {string} stem
 * @returns {string}
 */
export function createDocumentId(year, stem) {
  const digest = createHash('sha256').update(stem.normalize('NFC'), 'utf8').digest('hex').slice(0, 12);
  return `doc-${year}-${digest}`;
}

/**
 * Parse a Chinese archive filename into year, title, source and a deterministic id.
 *
 * Expected shape: `<year>[separator]<title><delimiter><source>.md`, where the
 * delimiter between title and source is (in priority order) a run of two or
 * more hyphens/dashes (`--`, `---`, `——`), a full-width/ASCII vertical bar
 * (`｜`, `|`), or a Chinese/ASCII colon (`：`, `:`). Chinese colons and
 * vertical bars inside the title are preserved when a higher-priority
 * delimiter is present.
 *
 * @param {string} filename Basename of a markdown file (no directory path).
 * @returns {ParsedFilename}
 */
