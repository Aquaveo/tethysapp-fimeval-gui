// reactapp/src/Dropzone.tsx
// File picker + drop target. With `allowFolders` it also takes a whole folder
// (picked or dropped) and .zip archives, expanding them into plain files via
// expandInputs (FIMEVAL-FE42 / FE43) so callers only ever see accepted files.
import { useRef, useState, type ChangeEvent, type DragEvent } from 'react';
import { expandDropped, expandFiles, type DropItemLike, type ExpandResult } from './expandInputs';
import './Dropzone.css';

interface DropzoneProps {
  label: string;
  multiple: boolean;
  accept: string[]; // lowercase extensions, e.g. ['.tif', '.tiff']
  /** Also accept a folder (picker + drop) and .zip archives of `accept` files. */
  allowFolders?: boolean;
  onAccepted: (files: File[]) => void;
}

// Non-standard attribute that turns a file input into a folder picker
// (Chrome/Edge/Firefox/Safari all honour it). Not in React's typings.
const FOLDER_INPUT_ATTRS = { webkitdirectory: '' } as Record<string, string>;

function Dropzone({ label, multiple, accept, allowFolders = false, onAccepted }: DropzoneProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const folderRef = useRef<HTMLInputElement>(null);
  const [dragOver, setDragOver] = useState(false);
  const [skipped, setSkipped] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  // .zip is only offered when folders/archives are allowed.
  const pickerAccept = allowFolders ? [...accept, '.zip'] : accept;

  const finish = (res: ExpandResult) => {
    setSkipped(res.skipped);
    if (res.files.length > 0) onAccepted(multiple ? res.files : res.files.slice(0, 1));
  };

  const handleFiles = async (fileList: FileList | null) => {
    if (!fileList) return;
    setBusy(true);
    try {
      finish(await expandFiles(Array.from(fileList), accept));
    } finally {
      setBusy(false);
    }
  };

  const onDrop = async (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragOver(false);
    setBusy(true);
    try {
      if (allowFolders && e.dataTransfer.items?.length) {
        // Items (not files) carry directory entries for dropped folders.
        const items = Array.from(e.dataTransfer.items) as unknown as DropItemLike[];
        finish(await expandDropped(items, accept));
      } else {
        finish(await expandFiles(Array.from(e.dataTransfer.files), accept));
      }
    } finally {
      setBusy(false);
    }
  };

  const onChange = (e: ChangeEvent<HTMLInputElement>) => {
    void handleFiles(e.target.files);
    e.target.value = ''; // allow re-selecting the same file
  };

  return (
    <div className="dropzone-wrap">
      <div
        className={`dropzone ${dragOver ? 'dropzone--over' : ''}`}
        role="button"
        tabIndex={0}
        aria-busy={busy}
        onClick={() => inputRef.current?.click()}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            inputRef.current?.click();
          }
        }}
        onDragOver={(e) => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={onDrop}
      >
        <span className="dropzone-arrow">&#8595;</span>
        <span className="dropzone-label">
          {busy ? (
            'Extracting\u2026'
          ) : (
            <>
              {label} or{' '}
              <button type="button" className="dropzone-browse"
                onClick={(e) => { e.stopPropagation(); inputRef.current?.click(); }}>
                browse files
              </button>
              {allowFolders && (
                <>
                  {' / '}
                  <button type="button" className="dropzone-browse"
                    onClick={(e) => { e.stopPropagation(); folderRef.current?.click(); }}>
                    browse folder
                  </button>
                </>
              )}
            </>
          )}
        </span>
        <input
          ref={inputRef}
          type="file"
          className="dropzone-input"
          multiple={multiple}
          accept={pickerAccept.join(',')}
          onChange={onChange}
        />
        {allowFolders && (
          <input
            ref={folderRef}
            type="file"
            className="dropzone-input"
            multiple
            {...FOLDER_INPUT_ATTRS}
            onChange={onChange}
          />
        )}
      </div>
      {skipped.length > 0 && (
        <p className="dropzone-error" title={skipped.join(', ')}>
          Ignored {skipped.length} {skipped.length === 1 ? 'entry' : 'entries'} that{' '}
          {skipped.length === 1 ? "isn't" : "aren't"} {accept.join('/')}
          {allowFolders ? ' (or a readable .zip)' : ''}: {skipped.slice(0, 3).join(', ')}
          {skipped.length > 3 ? '\u2026' : ''}
        </p>
      )}
    </div>
  );
}

export default Dropzone;
