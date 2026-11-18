import { describe, it, expect } from 'vitest';
import { BlobWriter, TextReader, ZipWriter, configure } from '@zip.js/zip.js';
import {
  expandFiles,
  collectEntryFiles,
  missingShapefileParts,
  expandDropped,
  type DirLikeEntry,
} from './expandInputs';

configure({ useWebWorkers: false });

const RASTER = ['.tif', '.tiff'];
const SHAPE = ['.shp', '.shx', '.dbf', '.prj', '.cpg'];

const file = (name: string, body = 'x') => new File([body], name);

// Build a real .zip File containing the given entries (name -> text body).
async function zipOf(entries: Record<string, string>, name = 'bundle.zip'): Promise<File> {
  const writer = new ZipWriter(new BlobWriter('application/zip'));
  for (const [entryName, body] of Object.entries(entries)) {
    await writer.add(entryName, new TextReader(body));
  }
  const blob = await writer.close();
  return new File([blob], name, { type: 'application/zip' });
}

describe('expandFiles — plain files', () => {
  it('passes accepted files through and reports the rest as skipped', async () => {
    const res = await expandFiles([file('a.tif'), file('notes.txt'), file('B.TIFF')], RASTER);
    expect(res.files.map((f) => f.name)).toEqual(['a.tif', 'B.TIFF']);
    expect(res.skipped).toEqual(['notes.txt']);
  });
});

describe('expandFiles — .zip archives', () => {
  it('extracts accepted entries as Files named by their basename', async () => {
    const zip = await zipOf({ 'sub/dir/flood_1.tif': 'AAA', 'flood_2.tiff': 'BB' });
    const res = await expandFiles([zip], RASTER);
    expect(res.files.map((f) => f.name).sort()).toEqual(['flood_1.tif', 'flood_2.tiff']);
    const f1 = res.files.find((f) => f.name === 'flood_1.tif')!;
    expect(await f1.text()).toBe('AAA');
    expect(res.skipped).toEqual([]);
  });

  it('skips directories, __MACOSX junk, dotfiles, nested zips and other extensions', async () => {
    const zip = await zipOf({
      'ok.tif': 'x',
      'readme.md': 'x',
      '__MACOSX/._ok.tif': 'x',
      '.DS_Store': 'x',
      'inner.zip': 'x',
    });
    const res = await expandFiles([zip], RASTER);
    expect(res.files.map((f) => f.name)).toEqual(['ok.tif']);
    expect(res.skipped.sort()).toEqual(['inner.zip', 'readme.md']);
  });

  it('mixes zips and plain files in one call', async () => {
    const zip = await zipOf({ 'aoi.shp': 's', 'aoi.shx': 'x', 'aoi.dbf': 'd', 'aoi.prj': 'p' });
    const res = await expandFiles([zip, file('extra.cpg')], SHAPE);
    expect(res.files.map((f) => f.name).sort()).toEqual(
      ['aoi.dbf', 'aoi.prj', 'aoi.shp', 'aoi.shx', 'extra.cpg'],
    );
  });

  it('reports an unreadable .zip as skipped instead of throwing', async () => {
    const res = await expandFiles([file('broken.zip', 'this is not a zip')], RASTER);
    expect(res.files).toEqual([]);
    expect(res.skipped).toEqual(['broken.zip']);
  });
});

describe('collectEntryFiles — dropped folders', () => {
  // Minimal stand-ins for the browser's FileSystemEntry tree.
  const fileEntry = (f: File): DirLikeEntry => ({
    isFile: true, isDirectory: false, name: f.name,
    file: (ok) => ok(f),
  });
  const dirEntry = (name: string, children: DirLikeEntry[]): DirLikeEntry => {
    let served = false;
    return {
      isFile: false, isDirectory: true, name,
      createReader: () => ({
        readEntries: (ok) => {
          // The real API returns batches, then an empty batch to signal the end.
          if (served) { ok([]); return; }
          served = true; ok(children);
        },
      }),
    };
  };

  it('walks nested directories and returns every file', async () => {
    const tree = dirEntry('runs', [
      fileEntry(file('a.tif')),
      dirEntry('deeper', [fileEntry(file('b.tif')), fileEntry(file('c.txt'))]),
    ]);
    const files = await collectEntryFiles(tree);
    expect(files.map((f) => f.name).sort()).toEqual(['a.tif', 'b.tif', 'c.txt']);
  });

  it('returns a single file for a file entry', async () => {
    const files = await collectEntryFiles(fileEntry(file('solo.tif')));
    expect(files.map((f) => f.name)).toEqual(['solo.tif']);
  });
});

describe('missingShapefileParts', () => {
  it('is empty for a complete bundle', () => {
    const bundle = [file('a.shp'), file('a.shx'), file('a.dbf'), file('a.prj')];
    expect(missingShapefileParts(bundle)).toEqual([]);
  });

  it('names each missing required part, in a stable order', () => {
    expect(missingShapefileParts([file('a.shp')])).toEqual(['.shx', '.dbf', '.prj']);
    expect(missingShapefileParts([file('a.shp'), file('a.shx'), file('a.dbf')])).toEqual(['.prj']);
  });

  it('matches extensions case-insensitively', () => {
    const bundle = [file('A.SHP'), file('A.SHX'), file('A.DBF'), file('A.PRJ')];
    expect(missingShapefileParts(bundle)).toEqual([]);
  });

  it('ignores files with no extension', () => {
    const bundle = [file('README'), file('a.shp'), file('a.shx'), file('a.dbf'), file('a.prj')];
    expect(missingShapefileParts(bundle)).toEqual([]);
    expect(missingShapefileParts([file('shp')])).toEqual(['.shp', '.shx', '.dbf', '.prj']);
  });

  it('treats an empty selection as missing everything', () => {
    expect(missingShapefileParts([])).toEqual(['.shp', '.shx', '.dbf', '.prj']);
  });
});

describe('expandDropped — drag-and-drop items', () => {
  // Stand-ins for DataTransferItem: a folder item exposes an entry tree, a
  // plain file item only a File.
  const fileItem = (f: File) => ({ kind: 'file', webkitGetAsEntry: () => null, getAsFile: () => f });
  const folderItem = (name: string, files: File[]) => ({
    kind: 'file',
    getAsFile: () => null,
    webkitGetAsEntry: () => {
      let served = false;
      return {
        isFile: false, isDirectory: true, name,
        createReader: () => ({
          readEntries: (ok: (e: DirLikeEntry[]) => void) => {
            if (served) { ok([]); return; }
            served = true;
            ok(files.map((f) => ({ isFile: true, isDirectory: false, name: f.name, file: (cb: (x: File) => void) => cb(f) })));
          },
        }),
      };
    },
  });

  it('expands dropped folders and files together, filtering by extension', async () => {
    const items = [
      folderItem('cands', [file('c1.tif'), file('junk.xml')]),
      fileItem(file('c2.tiff')),
      fileItem(file('notes.txt')),
    ];
    const res = await expandDropped(items, RASTER);
    expect(res.files.map((f) => f.name).sort()).toEqual(['c1.tif', 'c2.tiff']);
    expect(res.skipped.sort()).toEqual(['junk.xml', 'notes.txt']);
  });

  it('ignores non-file items (e.g. dragged text)', async () => {
    const res = await expandDropped([{ kind: 'string', webkitGetAsEntry: () => null, getAsFile: () => null }], RASTER);
    expect(res).toEqual({ files: [], skipped: [] });
  });
});
