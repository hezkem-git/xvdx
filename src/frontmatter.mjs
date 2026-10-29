import { parseMarkdownFilename } from './filename-parser.mjs';
import { assessRisk } from './risk.mjs';

export const FRONTMATTER_START = '---\n';
export const FRONTMATTER_END = '---\n';

export class FrontmatterError extends Error {
  /**
   * @param {string} code
   * @param {string} message
   */
  constructor(code, message) {
    super(message);
    this.name = 'FrontmatterError';
    this.code = code;
  }
}

/**
 * Escape a string for safe inclusion as a YAML double-quoted scalar.
 * @param {string} value
 * @returns {string}
 */
export function quoteYaml(value) {
  if (typeof value !== 'string') {
    throw new TypeError('YAML scalar must be a string');
  }
  return JSON.stringify(value.normalize('NFC'));
}

/**
 * Split a document into existing frontmatter and body content.
 * Only a leading `---` line followed eventually by a closing `---` line
 * counts as frontmatter; BOM and leading whitespace are stripped.
 *
 * @param {string} content
 * @returns {{ frontmatter: string | null, body: string, prefix: string }}
 */
