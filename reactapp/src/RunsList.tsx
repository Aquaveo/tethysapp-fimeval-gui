// reactapp/src/RunsList.tsx
// The persistent Runs column: the user's runs from GET api/jobs, click to open a
// run's detail (/runs/:jobId), with the routed run highlighted. Polls while any
// run is in progress, and refetches at once on navigation to a run (FE64: the
// wizard navigates to the new run the moment it's submitted, before the next poll).
// Finished runs get a × that deletes them after an inline confirm (FE58).
import { useEffect, useState } from 'react';
import { useMatch, useNavigate } from 'react-router-dom';
import { deleteJob, fetchJobs, type Job } from './api';
import { methodLabel } from './methodLabel';
import './RunsList.css';

const STATUS: Record<Job['status'], { cls: string; label: string }> = {
  complete: { cls: 'ok', label: 'Completed' },
  running: { cls: 'run', label: 'Running' },
  queued: { cls: 'run', label: 'Queued' },
  submitted: { cls: 'run', label: 'Submitted' },
  error: { cls: 'err', label: 'Error' },
};

function relTime(iso: string | null): string {
  if (!iso) return '';
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return '';
  const s = Math.floor((Date.now() - t) / 1000);
  if (s < 60) return 'just now';
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h} h ago`;
  const d = Math.floor(h / 24);
  if (d === 1) return 'yesterday';
  if (d < 7) return `${d} days ago`;
  return new Date(t).toLocaleDateString();
}

const isActive = (s: Job['status']) => s === 'running' || s === 'queued' || s === 'submitted';

export default function RunsList() {
  const [jobs, setJobs] = useState<Job[] | null>(null);
  const [failed, setFailed] = useState(false);
  const navigate = useNavigate();
  const selectedId = useMatch('/runs/:jobId')?.params.jobId;

  // FE58: the run awaiting delete confirmation, the one being deleted, and the
  // last delete error (shown inline under that run's card).
  const [confirmId, setConfirmId] = useState<number | null>(null);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const [deleteError, setDeleteError] = useState<{ id: number; msg: string } | null>(null);

  const confirmDelete = async (id: number) => {
    setDeletingId(id);
    setDeleteError(null);
    try {
      await deleteJob(id);
      setJobs((prev) => prev?.filter((x) => x.job_id !== id) ?? prev);
      setConfirmId(null);
      // Deleting the open run returns the detail pane to its empty state.
      if (String(id) === selectedId) navigate('/');
      setTick((t) => t + 1); // refetch: run numbers may have changed
    } catch (e) {
      setDeleteError({ id, msg: e instanceof Error ? e.message : 'Could not delete the run.' });
    } finally {
      setDeletingId(null);
    }
  };

  // Each run of this effect does one fetch and schedules the next via `tick`:
  // fast while something is in flight, slowly otherwise. It is also keyed on
  // the routed run (FE64), so navigating to a run — in particular the one the
  // wizard just submitted — cancels the pending poll and fetches immediately.
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const next = (ms: number) => {
      timer = setTimeout(() => setTick((t) => t + 1), ms);
    };
    (async () => {
      try {
        const j = await fetchJobs();
        if (cancelled) return;
        setJobs(j);
        setFailed(false);
        next(j.some((x) => isActive(x.status)) ? 3000 : 15000);
      } catch {
        if (cancelled) return;
        setFailed(true);
        next(8000);
      }
    })();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [tick, selectedId]);

  return (
    <div className="runs">
      <div className="runs-head">
        <h2>Runs</h2>
        {jobs && <span className="runs-count">{jobs.length}</span>}
      </div>
      <div className="runs-scroll">
        {jobs === null && !failed && <p className="runs-msg">Loading&hellip;</p>}
        {failed && jobs === null && <p className="runs-msg">Couldn&rsquo;t load your runs.</p>}
        {jobs && jobs.length === 0 && (
          <p className="runs-msg">No runs yet — start one with &ldquo;＋ New Evaluation&rdquo;.</p>
        )}
        {jobs?.map((j) => {
          const st = STATUS[j.status] ?? { cls: 'run', label: j.status };
          const label = `#${j.run_number ?? j.job_id}`;
          const confirming = confirmId === j.job_id;
          return (
            <div key={j.job_id} className="run-row">
              <button
                type="button"
                className={'run-item' + (String(j.job_id) === selectedId ? ' selected' : '')}
                onClick={() => navigate(`/runs/${j.job_id}`)}
              >
                <div className="run-top">
                  <span className="run-num">{label}</span>
                  <span className={`pill ${st.cls}`}>{st.label}</span>
                </div>
                <div className="run-method">
                  {methodLabel(j.method, j.sub_method)}
                </div>
                <div className="run-sub">{relTime(j.created)}</div>
              </button>
              {!isActive(j.status) && !confirming && (
                <button
                  type="button"
                  className="run-del"
                  aria-label={`Delete run ${label}`}
                  title="Delete this run"
                  onClick={() => { setConfirmId(j.job_id); setDeleteError(null); }}
                >
                  &times;
                </button>
              )}
              {confirming && (
                <div className="run-confirm" role="group" aria-label={`Confirm deleting run ${label}`}>
                  <span>Delete run {label} and its files? This can&rsquo;t be undone.</span>
                  <div className="run-confirm-actions">
                    <button type="button" className="run-confirm-del"
                      disabled={deletingId === j.job_id}
                      onClick={() => void confirmDelete(j.job_id)}>
                      {deletingId === j.job_id ? 'Deleting\u2026' : 'Delete'}
                    </button>
                    <button type="button" className="run-confirm-cancel"
                      disabled={deletingId === j.job_id}
                      onClick={() => { setConfirmId(null); setDeleteError(null); }}>
                      Cancel
                    </button>
                  </div>
                  {deleteError?.id === j.job_id && (
                    <p className="run-del-err" role="alert">{deleteError.msg}</p>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
