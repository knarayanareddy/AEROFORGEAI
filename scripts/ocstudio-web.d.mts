export interface OcsResolvedFile {
  file: string;
  size: number;
  contentType: string;
}

export const OCS_MISSING_MESSAGE: string;
export const OCS_ROUTE_PREFIXES: readonly string[];

export function resolveOcsWebDir(root: string, override?: string): string;
export function ocsRequestRelativePath(pathname: string): string | null;
export function ocsContentType(file: string): string;
export function resolveOcsFile(dir: string, relativePath: string): Promise<OcsResolvedFile | null>;
export function ocsResponseHeaders(resolved: OcsResolvedFile): Record<string, string | number>;
export function readOcsVersion(dir: string): Promise<Record<string, unknown> | null>;
