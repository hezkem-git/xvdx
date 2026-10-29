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
