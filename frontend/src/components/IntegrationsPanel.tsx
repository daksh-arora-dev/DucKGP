import { useEffect, useState } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { ChevronDown, Loader2, Lock, MessageSquarePlus, RefreshCw } from 'lucide-react';
import { CATEGORIES, type IntegrationDef } from '../core/integrations';
import { useIntegrations } from '../core/IntegrationsProvider';
import { spring } from '../core/motion';
import EcosystemRing from './EcosystemRing';
import { Modal } from './ui';
import { apiRequest } from '../lib/api';
import { toast } from '../core/toast';

interface Props { onPrompt: (prompt: string) => void; onView: (v: 'library') => void; focusId?: string | null }

const KIND_LABEL = { account: 'Your account', 'public-tool': 'Built-in tool', workspace: 'Built in' } as const;

export default function IntegrationsPanel({ onPrompt, onView, focusId }: Props) {
  const { defs, states, connect, disconnect, refresh } = useIntegrations();
  const [open, setOpen] = useState<string | null>(focusId ?? null);
  const [indexDialogOpen, setIndexDialogOpen] = useState(false);
  const [monthsBack, setMonthsBack] = useState(6);
  const [indexConsent, setIndexConsent] = useState(false);
  const [indexBusy, setIndexBusy] = useState(false);
  const [indexError, setIndexError] = useState('');
  const [indexStatus, setIndexStatus] = useState<{ enabled: boolean; status?: string; last_synced_at?: string | null; last_error?: string | null; worker_stopping?: boolean } | null>(null);
  const gmailConnected = states.gmail?.status === 'connected';

  useEffect(() => {
    if (open !== 'gmail' || !gmailConnected) return;
    let active = true;
    let timer: number | undefined;
    const loadStatus = async () => {
      try {
        const status = await apiRequest<{ enabled: boolean; status?: string; last_synced_at?: string | null; last_error?: string | null; worker_stopping?: boolean }>('/gmail/indexing/status');
        if (!active) return;
        setIndexStatus(status);
        setIndexError('');
        if (['queued', 'backfilling', 'syncing'].includes(status.status ?? '') || (status.status === 'paused' && status.worker_stopping)) {
          timer = window.setTimeout(() => { void loadStatus(); }, 4000);
        }
      } catch (error) {
        if (active) setIndexError(error instanceof Error ? error.message : 'Could not check Gmail indexing.');
      }
    };
    void loadStatus();
    return () => { active = false; if (timer !== undefined) window.clearTimeout(timer); };
  }, [open, gmailConnected, indexStatus?.status]);

  async function startIndexing() {
    if (!indexConsent || indexBusy) return;
    setIndexBusy(true);
    setIndexError('');
    try {
      await apiRequest('/gmail/indexing', 'POST', { consent: true, months_back: monthsBack });
      setIndexStatus({ enabled: true, status: 'queued' });
      setIndexDialogOpen(false);
      setIndexConsent(false);
      toast('success', 'Gmail indexing queued', `DucKGP will index the last ${monthsBack} months.`);
    } catch (error) {
      setIndexError(error instanceof Error ? error.message : 'Could not start Gmail indexing.');
    } finally {
      setIndexBusy(false);
    }
  }

  async function pauseIndexing() {
    setIndexBusy(true);
    setIndexError('');
    try {
      await apiRequest('/gmail/indexing/pause', 'POST');
      setIndexStatus((current) => current ? { ...current, status: 'paused', worker_stopping: true } : current);
      toast('info', 'Gmail indexing paused', 'Your saved email index remains searchable.');
    } catch (error) {
      setIndexError(error instanceof Error ? error.message : 'Could not pause Gmail indexing.');
    } finally { setIndexBusy(false); }
  }

  async function resumeIndexing() {
    setIndexBusy(true);
    setIndexError('');
    try {
      await apiRequest('/gmail/indexing/resume', 'POST');
      setIndexStatus((current) => current ? { ...current, status: 'queued' } : current);
      toast('success', 'Gmail indexing resumed');
    } catch (error) {
      setIndexError(error instanceof Error ? error.message : 'Could not resume Gmail indexing.');
    } finally { setIndexBusy(false); }
  }

  const card = (d: IntegrationDef) => {
    const st = states[d.id];
    const Icon = d.icon;
    const connected = st?.status === 'connected';
    const isOpen = open === d.id;
    const badge = d.kind === 'account'
      ? connected ? ['connected', 'Connected'] : st?.status === 'checking' ? ['checking', 'Checking…'] : st?.status === 'error' ? ['error', 'Status unavailable'] : ['disconnected', 'Not connected']
      : ['builtin', KIND_LABEL[d.kind]];
    return (
      <motion.div key={d.id} layout transition={spring} className="int-card">
        <button type="button" className="int-head" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : d.id)}>
          <span className="int-icon"><Icon size={18} /></span>
          <span className="int-title"><strong>{d.name}</strong><small>{d.description}</small></span>
          <span className={`pill ${badge[0]}`}>{badge[1]}</span>
          <ChevronDown size={16} className={`chev ${isOpen ? 'open' : ''}`} />
        </button>
        <AnimatePresence initial={false}>
          {isOpen && (
            <motion.div className="int-body" initial={{ height: 0, opacity: 0 }} animate={{ height: 'auto', opacity: 1 }} exit={{ height: 0, opacity: 0 }} transition={spring}>
              <div className="int-body-inner">
                {d.note && <p className="note">{d.note}</p>}
                {st?.error && <p className="error-text" role="alert">{st.error}</p>}
                {connected && st?.label && <p className="muted">Connected as <strong>{st.label}</strong></p>}
                {d.id === 'gmail' && connected && (
                  <div className="gmail-index">
                    <div>
                      <strong>Email index</strong>
                      <p className="muted small">
                        {['active', 'indexed'].includes(indexStatus?.status ?? '') ? 'Ready to search indexed mail. New mail is not synced automatically.'
                          : indexStatus?.status === 'paused' ? indexStatus.worker_stopping ? 'Stopping after the current page. Saved mail stays searchable.' : 'Paused. Saved mail is still searchable.'
                          : indexStatus?.status === 'queued' ? 'Waiting for the worker to start.'
                            : ['backfilling', 'syncing'].includes(indexStatus?.status ?? '') ? 'Indexing your mail…'
                              : indexStatus?.status === 'failed' ? 'Indexing failed. Check the error below.'
                                : 'Not started. Live Gmail search still works.'}
                        {indexStatus?.last_synced_at && ['active', 'indexed'].includes(indexStatus.status ?? '') ? ` Indexed ${new Date(indexStatus.last_synced_at).toLocaleString()}.` : ''}
                      </p>
                    </div>
                    {indexStatus?.status === 'paused' ? <button type="button" className="btn ghost" disabled={indexBusy || indexStatus.worker_stopping} onClick={() => { void resumeIndexing(); }}>{indexStatus.worker_stopping ? 'Stopping…' : 'Resume indexing'}</button>
                      : ['queued', 'backfilling', 'syncing'].includes(indexStatus?.status ?? '')
                        ? <button type="button" className="btn ghost" disabled={indexBusy} onClick={() => { void pauseIndexing(); }}>Pause indexing</button>
                        : <button type="button" className="btn ghost" disabled={indexBusy}
                          onClick={() => { setIndexConsent(false); setIndexDialogOpen(true); }}>
                      {indexBusy ? <Loader2 className="spin" size={14} /> : null}
                      {['active', 'indexed'].includes(indexStatus?.status ?? '') ? 'Reindex mail' : 'Index Gmail'}
                    </button>}
                    {(indexStatus?.last_error || indexError) && <p className="error-text" role="alert">{indexStatus?.last_error || indexError}</p>}
                  </div>
                )}
                {d.tools && <p className="meta"><b>Tools</b> {d.tools.map((t) => <code key={t}>{t}</code>)}</p>}
                {d.permissions && <div className="meta"><b><Lock size={12} /> Permissions</b><ul>{d.permissions.map((p) => <li key={p}>{p}</li>)}</ul></div>}
                {d.setup && !connected && <div className="meta"><b>Setup</b><ul>{d.setup.map((p) => <li key={p}>{p}</li>)}</ul></div>}
                <div className="row gap wrap">
                  {d.connection && (connected
                    ? <button type="button" className="btn ghost" disabled={st?.busy} onClick={() => { void disconnect(d.id); }}>{st?.busy && <Loader2 className="spin" size={14} />} Disconnect</button>
                    : <button type="button" className="btn primary" disabled={st?.busy || st?.status === 'checking'} onClick={() => { void connect(d.id); }}>{st?.busy && <Loader2 className="spin" size={14} />} Connect {d.name}</button>)}
                  {d.connection && <button type="button" className="btn ghost" onClick={() => { void refresh(d.id); }}><RefreshCw size={14} /> Recheck</button>}
                  {d.actions.map((a) => {
                    const blocked = a.needsConnection && !connected;
                    return (
                      <button key={a.id} type="button" className="btn ghost" disabled={blocked} title={blocked ? `Connect ${d.name} first` : undefined}
                        onClick={() => { if (a.view) onView(a.view); else if (a.prompt) onPrompt(a.prompt); }}>
                        <MessageSquarePlus size={14} /> {a.label}
                      </button>
                    );
                  })}
                </div>
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </motion.div>
    );
  };

  return (
    <div className="integrations">
      <EcosystemRing onOpenIntegration={(id) => setOpen(id)} />
      {CATEGORIES.map((cat) => {
        const items = defs.filter((d) => d.availability !== 'planned' && d.category === cat);
        if (!items.length) return null;
        return <section key={cat}><h3 className="group-title">{cat}</h3><div className="int-list">{items.map(card)}</div></section>;
      })}
      <Modal open={indexDialogOpen} onClose={() => setIndexDialogOpen(false)} title="Index Gmail">
        <div className="modal-body stack">
          <p className="muted">DucKGP reads the selected period and stores searchable text in your private database. Email text is also sent to Google Gemini to create search embeddings. DucKGP cannot send, delete, or change emails.</p>
          <label className="field-inline">Look back
            <select value={monthsBack} onChange={(event) => setMonthsBack(Number(event.target.value))}>
              {[1, 3, 6, 12, 24, 60, 120].map((months) => <option key={months} value={months}>{months} months</option>)}
            </select>
          </label>
          <label className="check"><input type="checkbox" checked={indexConsent} onChange={(event) => setIndexConsent(event.target.checked)} /> I consent to indexing these Gmail messages.</label>
        </div>
        <footer className="modal-foot">
          <button type="button" className="btn ghost" onClick={() => setIndexDialogOpen(false)}>Cancel</button>
          <button type="button" className="btn primary" disabled={!indexConsent || indexBusy} onClick={() => { void startIndexing(); }}>
            {indexBusy && <Loader2 className="spin" size={14} />} Start indexing
          </button>
        </footer>
      </Modal>
    </div>
  );
}
