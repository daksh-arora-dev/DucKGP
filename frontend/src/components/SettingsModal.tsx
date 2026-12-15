import { useCallback, useEffect, useState, useSyncExternalStore, type ReactNode } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { Boxes, Brush, LayoutPanelLeft, LogOut, Monitor, Moon, Shield, Sun, User, Volume2 } from 'lucide-react';
import { Modal, Segmented, Slider, Switch } from './ui';
import IntegrationsPanel from './IntegrationsPanel';
import { resetPrefs, setAudioPrefs, setPrefs, usePrefs, type ThemePref } from '../core/prefs';
import { changeThemeAnimated } from '../core/theme';
import { audio, sfx } from '../core/audio';
import { duck } from '../core/duck';
import { useIntegrations } from '../core/IntegrationsProvider';
import { listShares, revokeShare, type ShareRecord } from '../lib/sharing';
import { supabase } from '../lib/supabase';
import { toast } from '../core/toast';
import { fadeUp } from '../core/motion';
import type { Capabilities } from '../lib/types';

export type SettingsSection = 'appearance' | 'layout' | 'sound' | 'integrations' | 'account' | 'privacy';
const SECTIONS: Array<{ id: SettingsSection; label: string; icon: ReactNode }> = [
  { id: 'appearance', label: 'Appearance', icon: <Brush size={16} /> },
  { id: 'layout', label: 'Layout', icon: <LayoutPanelLeft size={16} /> },
  { id: 'sound', label: 'Sound', icon: <Volume2 size={16} /> },
  { id: 'integrations', label: 'Integrations', icon: <Boxes size={16} /> },
  { id: 'account', label: 'Account', icon: <User size={16} /> },
  { id: 'privacy', label: 'Privacy', icon: <Shield size={16} /> },
];

const Row = ({ title, desc, children }: { title: string; desc?: string; children: ReactNode }) => (
  <div className="set-row"><div><strong>{title}</strong>{desc && <small>{desc}</small>}</div><div className="set-ctl">{children}</div></div>
);

function Appearance() {
  const p = usePrefs();
  return (<>
    <Row title="Theme">
      <Segmented<ThemePref> label="Theme" value={p.theme} onChange={(v, e) => changeThemeAnimated(() => setPrefs({ theme: v }), { x: e.clientX, y: e.clientY })}
        options={[{ value: 'system', label: 'System', icon: <Monitor size={14} /> }, { value: 'light', label: 'Light', icon: <Sun size={14} /> }, { value: 'dark', label: 'Dark', icon: <Moon size={14} /> }]} />
    </Row>
    <Row title="Motion">
      <Segmented label="Animation intensity" value={p.intensity} onChange={(v) => setPrefs({ intensity: v })} options={[{ value: 'full', label: 'Full' }, { value: 'calm', label: 'Calm' }, { value: 'off', label: 'Off' }]} />
    </Row>
    <Row title="Reduce motion"><Switch label="Reduce motion" checked={p.reducedMotion} onChange={(v) => setPrefs({ reducedMotion: v })} /></Row>
    <Row title="Density">
      <Segmented label="Density" value={p.density} onChange={(v) => setPrefs({ density: v })} options={[{ value: 'comfortable', label: 'Comfortable' }, { value: 'compact', label: 'Compact' }]} />
    </Row>
  </>);
}

function Layout() {
  const p = usePrefs();
  return <Row title="Chat width"><Segmented label="Chat width" value={p.chatWidth} onChange={(v) => setPrefs({ chatWidth: v })} options={[{ value: 'narrow', label: 'Narrow' }, { value: 'medium', label: 'Medium' }, { value: 'wide', label: 'Wide' }]} /></Row>;
}

function Sound() {
  const { audio: a } = usePrefs();
  const music = useSyncExternalStore((l) => audio.onMusicState(l), () => audio.musicState);
  const off = !a.master;
  return (<>
    <p className="note">Sound is off by default.</p>
    <Row title="Master audio"><Switch label="Master audio" checked={a.master} onChange={(v) => setAudioPrefs({ master: v })} /></Row>
    <Row title="Click sounds"><Switch label="Click sounds" checked={a.click} disabled={off} onChange={(v) => setAudioPrefs({ click: v })} /></Row>
    <Row title="Alerts"><Switch label="Alerts" checked={a.notify} disabled={off} onChange={(v) => setAudioPrefs({ notify: v })} /></Row>
    <Row title="Duck sounds"><Switch label="Duck sounds" checked={a.mascot} disabled={off} onChange={(v) => setAudioPrefs({ mascot: v })} /></Row>
    <Row title="Music"><Switch label="Music" checked={a.music} disabled={off} onChange={(v) => setAudioPrefs({ music: v })} /></Row>
    {music === 'waiting-for-gesture' && <p className="muted small">Click once to start music.</p>}
    <Row title="Effects"><Slider label="Effects volume" value={a.sfxVolume} disabled={off} onChange={(v) => setAudioPrefs({ sfxVolume: v })} /></Row>
    <Row title="Music volume"><Slider label="Music volume" value={a.musicVolume} disabled={off || !a.music} onChange={(v) => setAudioPrefs({ musicVolume: v })} /></Row>
    <div className="row gap wrap"><button type="button" className="btn ghost" disabled={off} onClick={() => sfx('notify')}>Preview chime</button><button type="button" className="btn ghost" disabled={off || !a.mascot} onClick={() => duck.quack()}>Preview quack</button></div>
  </>);
}

interface Profile { full_name: string; roll_number: string; institute_email: string; personal_email: string; department: string; programme: string; year_of_study: number }

function Account({ userId, email, onSignOut, onName }: { userId: string; email?: string; onSignOut: () => void; onName: (n: string) => void }) {
  const { defs, states } = useIntegrations();
  const [p, setP] = useState<Profile | null>(null);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        const { data, error } = await supabase.from('profiles').select('full_name, roll_number, institute_email, personal_email, department, programme, year_of_study').eq('id', userId).maybeSingle();
        if (!active) return;
        if (error) { setErr(error.message); return; }
        setP(data ? {
          full_name: data.full_name ?? '', roll_number: data.roll_number ?? '',
          institute_email: data.institute_email ?? '', personal_email: data.personal_email ?? '',
          department: data.department ?? '', programme: data.programme ?? '',
          year_of_study: data.year_of_study,
        } : null);
      } catch (error) {
        if (active) setErr(error instanceof Error ? error.message : 'Could not load profile.');
      }
    })();
    return () => { active = false; };
  }, [userId]);
  async function save() {
    if (!p) return;
    if (!p.full_name.trim() || !Number.isInteger(p.year_of_study) || p.year_of_study < 1 || p.year_of_study > 7) { setErr('Check your name and study year.'); return; }
    setBusy(true); setErr('');
    try {
      const { data, error } = await supabase.from('profiles').update({ full_name: p.full_name.trim(), roll_number: p.roll_number.trim(), institute_email: p.institute_email.trim(), personal_email: p.personal_email.trim(), department: p.department.trim(), programme: p.programme.trim(), year_of_study: p.year_of_study }).eq('id', userId).select('id');
      if (error) throw error;
      if (!data?.length) throw new Error('Profile was not saved.');
      onName(p.full_name.trim()); toast('success', 'Profile saved');
    } catch (error) {
      setErr(error instanceof Error ? error.message : 'Profile was not saved.');
    } finally {
      setBusy(false);
    }
  }
  const setText = (k: keyof Profile, value: string) => setP((cur) => cur ? { ...cur, [k]: k === 'year_of_study' ? Number(value) : value } : cur);
  const connected = defs.filter((d) => d.kind === 'account' && states[d.id]?.status === 'connected');
  return (<>
    <p className="muted">Signed in as <strong>{email}</strong></p>
    {p ? (
      <form className="profile-grid" onSubmit={(e) => { e.preventDefault(); void save(); }}>
        <label>Full name<input value={p.full_name} onChange={(e) => setText('full_name', e.target.value)} required /></label>
        <label>Roll number<input value={p.roll_number} onChange={(e) => setText('roll_number', e.target.value)} required /></label>
        <label>Institute email<input type="email" value={p.institute_email} onChange={(e) => setText('institute_email', e.target.value)} required /></label>
        <label>Personal email<input type="email" value={p.personal_email} onChange={(e) => setText('personal_email', e.target.value)} required /></label>
        <label>Department<input value={p.department} onChange={(e) => setText('department', e.target.value)} required /></label>
        <label>Programme<input value={p.programme} onChange={(e) => setText('programme', e.target.value)} required /></label>
        <label>Study year<input type="number" min={1} max={7} value={p.year_of_study} onChange={(e) => setText('year_of_study', e.target.value)} required /></label>
        <div className="row gap full"><button type="submit" className="btn primary" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button></div>
      </form>
    ) : !err && <p className="muted">Loading profile…</p>}
    {err && <p className="error-text" role="alert">{err}</p>}
    <h3 className="group-title">Connected accounts</h3>
    {connected.length ? <ul className="share-list">{connected.map((d) => <li key={d.id}><span>{d.name}{states[d.id]?.label ? ` · ${states[d.id]?.label}` : ''}</span></li>)}</ul> : <p className="muted small">No connected accounts.</p>}
    <div className="row gap"><button type="button" className="btn ghost" onClick={onSignOut}><LogOut size={15} /> Sign out</button></div>
  </>);
}

function Privacy({ caps }: { caps: Capabilities }) {
  const { defs, states, disconnect } = useIntegrations();
  const [shares, setShares] = useState<ShareRecord[] | null>(null);
  const [err, setErr] = useState('');
  const load = useCallback(async () => {
    if (!caps.sharing) return;
    try { setShares(await listShares()); } catch (e) { setErr(e instanceof Error ? e.message : 'Could not load shared links'); }
  }, [caps.sharing]);
  useEffect(() => { void load(); }, [load]);
  const active = (shares ?? []).filter((s) => !s.revoked_at && (!s.expires_at || Date.parse(s.expires_at) > Date.now()));
  const connected = defs.filter((d) => d.kind === 'account' && states[d.id]?.status === 'connected');
  return (<>
    <h3 className="group-title">Shared conversations</h3>
    {!caps.sharing ? <p className="note">Sharing unavailable.</p>
      : active.length === 0 ? <p className="muted small">No active links.</p>
      : <ul className="share-list">{active.map((s) => <li key={s.id}><span><strong>{s.title}</strong><br /><small>Created {new Date(s.created_at).toLocaleDateString()} · {s.expires_at ? `expires ${new Date(s.expires_at).toLocaleDateString()}` : 'no expiry'}</small></span>
        <button type="button" className="btn ghost danger-text" onClick={() => { void revokeShare(s.id).then(load).then(() => toast('info', 'Link revoked')).catch((e: unknown) => toast('error', 'Could not revoke', e instanceof Error ? e.message : undefined)); }}>Revoke</button></li>)}</ul>}
    {err && <p className="error-text" role="alert">{err}</p>}
    <h3 className="group-title">Authorized integrations</h3>
    {connected.length === 0 ? <p className="muted small">No authorized accounts.</p> : connected.map((d) => (
      <div key={d.id} className="perm-card"><div><strong>{d.name}</strong><ul>{d.permissions?.map((x) => <li key={x}>{x}</li>)}</ul></div>
        <button type="button" className="btn ghost danger-text" disabled={states[d.id]?.busy} onClick={() => { void disconnect(d.id); }}>Revoke access</button></div>))}
    <h3 className="group-title">On this device</h3>
    <Row title="Reset preferences"><button type="button" className="btn ghost" onClick={() => { resetPrefs(); toast('info', 'Preferences reset'); }}>Reset</button></Row>
  </>);
}

export default function SettingsModal({ open, section, onSection, onClose, userId, email, caps, onSignOut, onName, onPrompt, onView }: {
  open: boolean; section: SettingsSection; onSection: (s: SettingsSection) => void; onClose: () => void; userId: string; email?: string; caps: Capabilities;
  onSignOut: () => void; onName: (n: string) => void; onPrompt: (p: string) => void; onView: (v: 'library') => void;
}) {
  return (
    <Modal open={open} onClose={onClose} title="Settings" wide className="settings">
      <div className="settings-layout">
        <nav className="settings-nav" aria-label="Settings sections">
          {SECTIONS.map((s) => (
            <button key={s.id} type="button" className={section === s.id ? 'active' : ''} aria-current={section === s.id ? 'page' : undefined} onClick={() => onSection(s.id)}>
              {section === s.id && <motion.span layoutId="set-pill" className="set-pill" transition={{ type: 'spring', stiffness: 500, damping: 38 }} />}
              <span className="row-in">{s.icon}{s.label}</span>
            </button>
          ))}
        </nav>
        <div className="settings-body">
          <AnimatePresence mode="wait" initial={false}>
            <motion.div key={section} variants={fadeUp} initial="hidden" animate="show" exit="exit" className="stack">
              <h3 className="section-title">{SECTIONS.find((s) => s.id === section)?.label}</h3>
              {section === 'appearance' && <Appearance />}
              {section === 'layout' && <Layout />}
              {section === 'sound' && <Sound />}
              {section === 'integrations' && <IntegrationsPanel onPrompt={(t) => { onClose(); onPrompt(t); }} onView={(v) => { onClose(); onView(v); }} />}
              {section === 'account' && <Account userId={userId} email={email} onSignOut={onSignOut} onName={onName} />}
              {section === 'privacy' && <Privacy caps={caps} />}
            </motion.div>
          </AnimatePresence>
        </div>
      </div>
    </Modal>
  );
}
