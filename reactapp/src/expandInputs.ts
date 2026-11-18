// reactapp/src/expandInputs.ts
// Turn whatever a user hands the wizard — plain files, a .zip, a dropped or
// picked folder — into a flat list of plain files the existing presign/upload
// path already understands (FIMEVAL-FE42 / FE43). Pure module, no DOM.
import { BlobReader, BlobWriter, ZipReader, type Entry } from '@zip.js/zip.js';

export interface ExpandResult {
  files: File[];
  /** Names of entries that were dropped because they didn't match `accept`. */
  skipped: string[];
}

const hasExt = (name: string, accept: string[]) => {
  const lower = name.toLowerCase();
  return accept.some((ext) => lower.endsWith(ext));
};
const isZip = (name: string) => name.toLowerCase().endsWith('.zip');
const basename = (path: string) => path.split('/').pop() ?? path;

// Archive entries that are never inputs: directories, macOS resource forks,
// dotfiles (e.g. .DS_Store). Silently ignored — not even reported as skipped.
function isJunkEntry(entry: Entry): boolean {
  const path = entry.filename;
  if (path.startsWith('__MACOSX/') || path.includes('/__MACOSX/')) return true;
  return basename(path).startsWith('.');
}

async function expandZip(zip: File, accept: string[]): Promise<ExpandResult> {
  const files: File[] = [];
  const skipped: string[] = [];
  const reader = new ZipReader(new BlobReader(zip));
  try {
    for (const entry of await reader.getEntries()) {
      // `directory` discriminates zip.js's Entry union; checking it here (not in
      // the helper) lets TS narrow to a FileEntry with getData().
      if (entry.directory || isJunkEntry(entry)) continue;
      const name = basename(entry.filename);
      // Nested archives are out of scope (FE42) — report, don't recurse.
      if (!hasExt(name, accept) || isZip(name)) {
        skipped.push(name);
        continue;
      }
      const blob = await entry.getData(new BlobWriter());
      files.push(new File([blob], name, { lastModified: entry.lastModDate.getTime() }));
    }
  } finally {
    await reader.close();
  }
  return { files, skipped };
}

/**
 * Expand plain files and .zip archives into plain files with an accepted
 * extension. A .zip is read in place (central directory first, entries
 * inflated one at a time), and its matching entries become Files named by
 * their basename. Anything else is listed in `skipped`.
 */
export async function expandFiles(input: File[], accept: string[]): Promise<ExpandResult> {
  const files: File[] = [];
  const skipped: string[] = [];
  for (const f of input) {
    if (isZip(f.name)) {
      try {
        const r = await expandZip(f, accept);
        files.push(...r.files);
        skipped.push(...r.skipped);
      } catch {
        skipped.push(f.name); // corrupt / not really a zip
      }
    } else if (hasExt(f.name, accept)) {
      files.push(f);
    } else {
      skipped.push(f.name);
    }
  }
  return { files, skipped };
}

/**
 * The slice of the browser's FileSystemEntry API that folder drag-and-drop
 * needs (DataTransferItem.webkitGetAsEntry()). Typed structurally so tests
 * can build a tree without a DOM.
 */
export interface DirLikeEntry {
  isFile: boolean;
  isDirectory: boolean;
  name: string;
  file?: (ok: (f: File) => void, fail?: (e: unknown) => void) => void;
  createReader?: () => {
    readEntries: (ok: (entries: DirLikeEntry[]) => void, fail?: (e: unknown) => void) => void;
  };
}

/** Recursively collect every file under a dropped file/directory entry. */
export async function collectEntryFiles(entry: DirLikeEntry): Promise<File[]> {
  if (entry.isFile && entry.file) {
    const f = entry.file;
    return [await new Promise<File>((ok, fail) => f(ok, fail))];
  }
  if (entry.isDirectory && entry.createReader) {
    const reader = entry.createReader();
    const out: File[] = [];
    // readEntries returns batches; an empty batch signals the end.
    for (;;) {
      const batch = await new Promise<DirLikeEntry[]>((ok, fail) => reader.readEntries(ok, fail));
      if (batch.length === 0) break;
      for (const child of batch) out.push(...(await collectEntryFiles(child)));
    }
    return out;
  }
  return [];
}

// A shapefile is a bundle: .shp geometry, .shx index, .dbf attributes, and
// .prj (CRS — fimeval needs it to clip the AOI, so we require it up front
// rather than fail late in the worker).
export const REQUIRED_SHAPEFILE_PARTS = ['.shp', '.shx', '.dbf', '.prj'] as const;

/** Required shapefile extensions absent from `files`, in canonical order. */
export function missingShapefileParts(files: File[]): string[] {
  const present = new Set(files.map((f) => f.name.toLowerCase().slice(f.name.lastIndexOf('.'))));
  return REQUIRED_SHAPEFILE_PARTS.filter((ext) => !present.has(ext));
}

/** The slice of DataTransferItem that drag-and-drop needs (structural, for tests). */
export interface DropItemLike {
  kind: string;
  webkitGetAsEntry: () => DirLikeEntry | null;
  getAsFile: () => File | null;
}

/**
 * Expand the items of a drop event: dropped folders are walked, dropped files
 * (incl. .zip) pass to expandFiles. Non-file items (dragged text) are ignored.
 */
export async function expandDropped(items: DropItemLike[], accept: string[]): Promise<ExpandResult> {
  const raw: File[] = [];
  for (const item of items) {
    if (item.kind !== 'file') continue;
    const entry = item.webkitGetAsEntry();
    if (entry) {
      raw.push(...(await collectEntryFiles(entry)));
    } else {
      const f = item.getAsFile();
      if (f) raw.push(f);
    }
  }
  return expandFiles(raw, accept);
}
