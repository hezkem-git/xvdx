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
export function splitFrontmatter(content) {
  if (typeof content !== 'string') {
    throw new TypeError('Document content must be a string');
  }
  const withoutBom = content.replace(/^\uFEFF/, '');
  const lines = withoutBom.split(/\r?\n/);
  if (lines[0]?.trim() !== '---') {
    return { frontmatter: null, body: withoutBom, prefix: '' };
  }
  const prefix = content.slice(0, content.length - withoutBom.length);
  for (let i = 1; i < lines.length; i += 1) {
    if (lines[i].trim() === '---') {
      const frontmatter = lines.slice(1, i).join('\n');
      const bodyLines = lines.slice(i + 1);
      // Preserve the trailing newline of the original document, if any.
      const hadTrailingNewline = /\r?\n$/.test(withoutBom);
      let body = bodyLines.join('\n');
      if (hadTrailingNewline && body.length > 0 && !body.endsWith('\n')) {
        body += '\n';
      }
      return { frontmatter, body, prefix };
    }
  }
  throw new FrontmatterError('UNCLOSED_FRONTMATTER', 'Document starts with "---" but has no closing delimiter');
}

/**
 * Minimal YAML frontmatter map parser (flat `key: value` pairs only).
 * @param {string} frontmatter
 * @returns {Record<string, string | boolean | string[]>}
 */
export function parseFrontmatter(frontmatter) {
  const result = {};
  for (const rawLine of frontmatter.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith('#')) continue;
    const match = /^([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$/.exec(line);
    if (!match) {
      throw new FrontmatterError('INVALID_YAML_LINE', `Unsupported frontmatter line: ${line}`);
    }
    const [, key, rawValue] = match;
    const value = rawValue.trim();
    if (value === 'true') result[key] = true;
    else if (value === 'false') result[key] = false;
    else if (value.startsWith('[') && value.endsWith(']')) {
      const inner = value.slice(1, -1).trim();
      result[key] = inner
        ? inner.split(',').map((item) => item.trim().replace(/^["']|["']$/g, '')).filter(Boolean)
        : [];
    } else {
      result[key] = value.replace(/^["']|["']$/g, '');
    }
  }
  return result;
}

/**
 * Build a canonical frontmatter block for a document.
 *
 * @param {Object} params
 * @param {string} params.filename
 * @param {string} params.body
 * @param {string} [params.status='archived']
 * @returns {{ metadata: Record<string, unknown>, text: string }}
 */
export function buildFrontmatter({ filename, body, status = 'archived' }) {
  const parsed = parseMarkdownFilename(filename);
  const risk = assessRisk(`${parsed.title}\n${body}`);
  const metadata = {
    id: parsed.id,
    year: parsed.year,
    title: parsed.title,
    source: parsed.source,
    status,
    risk_flags: risk.risk_flags,
    review_required: risk.review_required,
  };

  const lines = [
    FRONTMATTER_START.trimEnd(),
    `id: ${quoteYaml(metadata.id)}`,
    `year: ${metadata.year}`,
    `title: ${quoteYaml(metadata.title)}`,
    `source: ${quoteYaml(metadata.source)}`,
    `status: ${quoteYaml(metadata.status)}`,
    `risk_flags: [${metadata.risk_flags.map(quoteYaml).join(', ')}]`,
    `review_required: ${metadata.review_required}`,
    FRONTMATTER_END.trimEnd(),
    '',
  ];
  return { metadata, text: lines.join('\n') };
}

/**
 * Normalize a Markdown document by replacing any existing frontmatter with a
 * canonical block derived from its filename and body.
 *
 * @param {Object} params
 * @param {string} params.filename
 * @param {string} params.content
 * @param {string} [params.status='archived']
 * @returns {{ metadata: Record<string, unknown>, content: string, changed: boolean }}
 */
export function normalizeDocument({ filename, content, status = 'archived' }) {
  const { frontmatter, body, prefix } = splitFrontmatter(content);
  const { metadata, text } = buildFrontmatter({ filename, body, status });
  const normalized = prefix + text + body.replace(/^\n+/, '');
  return {
    metadata,
    content: normalized,
    changed: normalized !== content,
  };
}

/**
 * Check whether a document already has canonical frontmatter.
 *
 * @param {string} content
 * @returns {boolean}
 */
export function hasCanonicalFrontmatter(content) {
  try {
    const { frontmatter } = splitFrontmatter(content);
    if (frontmatter === null) return false;
    const meta = parseFrontmatter(frontmatter);
    const required = ['id', 'year', 'title', 'source', 'status', 'review_required'];
    return required.every((key) => Object.hasOwn(meta, key)) && Array.isArray(meta.risk_flags);
  } catch {
    return false;
  }
}
