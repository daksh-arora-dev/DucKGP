import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { AnimatePresence, MotionConfig, motion } from 'motion/react';
import { ArrowDown, Menu } from 'lucide-react';
import Sidebar, { type NavView } from './components/Sidebar';
import Composer from './components/Composer';
import ChatMessage from './components/ChatMessage';
import Welcome from './components/Welcome';
import Duck from './components/Duck';
import type { SettingsSection } from './components/SettingsModal';
import ShareDialog from './components/ShareDialog';
import { ConfirmDialog, Toasts } from './components/ui';
import { IntegrationsProvider, useIntegrations } from './core/IntegrationsProvider';
import { setPrefs, usePrefs } from './core/prefs';
import { spring } from './core/motion';
import { useMediaQuery } from './core/hooks';
import { useAuth } from './auth/AuthProvider';
import { supabase } from './lib/supabase';
import { useChat } from './lib/useChat';
import { toast } from './core/toast';

const Library = lazy(() => import('./components/Library'));
const SettingsModal = lazy(() => import('./components/SettingsModal'));
const WIDTHS = { narrow: 680, medium: 820, wide: 1020 } as const;

function Shell() {
  const { session } = useAuth();
  const userId = session?.user.id ?? '';
  const email = session?.user.email;
  const prefs = usePrefs();
  const chat = useChat(userId);
  const { summary } = useIntegrations();
  const narrow = useMediaQuery('(max-width: 820px)');

  const [view, setView] = useState<NavView>('chat');
  const [name, setName] = useState('');
  const [mobileOpen, setMobileOpen] = useState(false);
  const [settings, setSettings] = useState<{ open: boolean; section: SettingsSection }>({ open: false, section: 'appearance' });
  const [shareFor, setShareFor] = useState<string | null>(null);
  const [deleteFor, setDeleteFor] = useState<string | null>(null);
  const [injected, setInjected] = useState<{ text: string; nonce: number } | null>(null);
  const [unseen, setUnseen] = useState(0);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const signOutRef = useRef(false);

  const { active, activeId, conversations, caps } = chat;
  const messages = active?.messages ?? [];
  const lastMsg = messages[messages.length - 1];
  const isNewChat = view === 'chat' && messages.length === 0;
  const openSettings = useCallback((section: SettingsSection = 'appearance') => setSettings({ open: true, section }), []);

  useEffect(() => {
    if (!userId) return;
    let off = false;
    void (async () => {
      try {
        const { data, error } = await supabase.from('profiles').select('full_name').eq('id', userId).maybeSingle();
        if (off) return;
        if (error) { toast('error', 'Profile unavailable', error.message); return; }
        if (data?.full_name) setName(String(data.full_name));
      } catch (error) {
        if (!off) toast('error', 'Profile unavailable', error instanceof Error ? error.message : undefined);
      }
    })();
    return () => { off = true; };
  }, [userId]);

  // Intelligent auto-scroll: follow only when the reader is already at the bottom.
  const toBottom = useCallback((smooth: boolean) => {
    const el = scrollRef.current; if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: smooth && prefs.intensity !== 'off' ? 'smooth' : 'auto' });
    stick.current = true; setUnseen(0);
  }, [prefs.intensity]);
  useEffect(() => { requestAnimationFrame(() => toBottom(false)); }, [activeId, view, toBottom]);
  useEffect(() => {
    if (!lastMsg) return;
    if (stick.current || lastMsg.role === 'user') requestAnimationFrame(() => toBottom(true));
    else setUnseen((n) => n + 1);
  }, [lastMsg?.id, chat.isBusy]); // eslint-disable-line react-hooks/exhaustive-deps
  const onScroll = () => { const el = scrollRef.current; if (!el) return; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 90; if (stick.current) setUnseen(0); };

  const goChat = useCallback(() => { setView('chat'); setMobileOpen(false); }, []);
  const newChat = useCallback(() => { chat.newChat(); goChat(); window.setTimeout(() => composerRef.current?.focus(), 80); }, [chat, goChat]);
  const send = useCallback((text: string) => { goChat(); void chat.send(text); }, [chat, goChat]);
  const inject = useCallback((text: string) => { goChat(); setInjected({ text, nonce: Date.now() }); }, [goChat]);
  const fromIntegration = useCallback((text: string) => { if (text.endsWith(' ')) inject(text); else send(text); }, [inject, send]);
  const signOut = useCallback(async () => {
    if (signOutRef.current) return; signOutRef.current = true;
    try {
      const { error } = await supabase.auth.signOut({ scope: 'local' });
      if (error) throw error;
    } catch (error) {
      toast('error', 'Could not sign out', error instanceof Error ? error.message : undefined);
      signOutRef.current = false;
    }
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey;
      const k = e.key.toLowerCase();
      const typing = /^(input|textarea|select)$/i.test((e.target as HTMLElement)?.tagName ?? '');
      if (mod && !e.shiftKey && k === 'b') { e.preventDefault(); if (narrow) setMobileOpen((o) => !o); else setPrefs({ sidebarCollapsed: !prefs.sidebarCollapsed }); }
      else if (k === '/' && !mod && !typing) { e.preventDefault(); goChat(); composerRef.current?.focus(); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [narrow, prefs.sidebarCollapsed, goChat]);

  if (chat.loading) return <div className="app-loading"><Duck size={96} interactive={false} /><p>Unpacking your conversations…</p></div>;
  if (chat.loadError) return <div className="app-loading"><Duck size={96} interactive={false} /><p role="alert">{chat.loadError}</p><button type="button" className="btn primary" onClick={chat.retryLoad}>Try again</button></div>;

  const deleting = conversations.find((c) => c.id === deleteFor);
  const sharing = conversations.find((c) => c.id === shareFor);
  const lastAssistantId = [...messages].reverse().find((m) => m.role === 'assistant' && !m.error)?.id;
  const userBefore = (id: string) => { const i = messages.findIndex((m) => m.id === id); for (let j = i - 1; j >= 0; j--) if (messages[j].role === 'user') return messages[j].content; return undefined; };
  const canDelete = caps.messageDelete !== false;
  const sidebarW = narrow ? 0 : prefs.sidebarCollapsed ? 68 : prefs.sidebarWidth;

  return (
    <MotionConfig reducedMotion={prefs.intensity === 'off' || prefs.reducedMotion ? 'always' : 'user'} transition={spring}>
      <div className="app" style={{ ['--sidebar-w' as string]: `${sidebarW}px`, ['--chat-w' as string]: `${WIDTHS[prefs.chatWidth]}px` }}>
        <Sidebar conversations={conversations} activeId={activeId} caps={caps} view={view} collapsed={prefs.sidebarCollapsed} width={prefs.sidebarWidth} mobile={narrow} mobileOpen={mobileOpen}
          name={name} email={email} onNew={newChat} onSelect={(id) => { chat.select(id); goChat(); }} onRename={(id, t) => { void chat.rename(id, t); }}
          onPin={(id) => { void chat.togglePin(id); }} onArchive={(id) => { void chat.toggleArchive(id); }} onShare={setShareFor} onDelete={setDeleteFor}
          onNav={(v) => { setView(v); setMobileOpen(false); }} onSettings={() => openSettings()}
          onResize={(w) => setPrefs({ sidebarWidth: w })} onToggleCollapse={() => setPrefs({ sidebarCollapsed: !prefs.sidebarCollapsed })} onCloseMobile={() => setMobileOpen(false)} />
        <main className="main">
          {(messages.length > 0 || narrow) && (
            <header className="topbar">
              {narrow && <button type="button" className="icon-btn" aria-label="Open history" onClick={() => setMobileOpen(true)}><Menu size={20} /></button>}
              {view === 'chat' && messages.length > 0 && <h2 className="top-title">{active?.title}</h2>}
            </header>
          )}
          {view === 'library' ? <div className="scroll"><Suspense fallback={null}><Library /></Suspense></div> : (
            <motion.div layout className={`chat-stage ${isNewChat ? 'is-empty' : 'has-messages'}`} transition={spring}>
              <div className="scroll" ref={scrollRef} onScroll={onScroll}>
                {messages.length === 0 ? <Welcome name={name} /> : (
                  <div className="thread" role="log" aria-live="polite" aria-label="Conversation">
                    {messages.map((m) => (
                      <ChatMessage key={m.id} message={m} isLastAssistant={m.id === lastAssistantId}
                        onRegenerate={() => { const t = userBefore(m.id); if (t) void chat.send(t); }}
                        onRetry={() => { const t = userBefore(m.id); if (t) { void chat.deleteMessage(activeId, m); void chat.send(t); } }}
                        onEdit={m.role === 'user' ? inject : undefined} onDelete={canDelete ? () => { void chat.deleteMessage(activeId, m); } : undefined} />
                    ))}
                    <AnimatePresence>{chat.isBusy && <Thinking key="thinking" />}</AnimatePresence>
                    {chat.stopped[activeId] && !chat.isBusy && (
                      <div className="note" role="status">Reply may still finish. <button type="button" className="link-btn" onClick={() => { void chat.checkLate(activeId); }}>Check again</button></div>
                    )}
                  </div>
                )}
              </div>
              <AnimatePresence>
                {unseen > 0 && <motion.button type="button" className="jump" initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: 12 }} onClick={() => toBottom(true)}><ArrowDown size={15} />{unseen} new</motion.button>}
              </AnimatePresence>
              <Composer centered={isNewChat} conversationId={activeId} onSend={(t) => { void chat.send(t); }} onStop={() => chat.cancel()} busy={chat.isBusy} focusRef={composerRef} injected={injected} />
            </motion.div>
          )}
        </main>
      </div>

      <Suspense fallback={null}><SettingsModal open={settings.open} section={settings.section} onSection={(s) => setSettings({ open: true, section: s })} onClose={() => setSettings((s) => ({ ...s, open: false }))}
        userId={userId} email={email} caps={caps} onSignOut={() => { void signOut(); }} onName={setName} onPrompt={fromIntegration} onView={(v) => { setView(v); setMobileOpen(false); }} /></Suspense>
      <ShareDialog conversationId={shareFor} title={sharing?.title ?? ''} onClose={() => setShareFor(null)} />
      <ConfirmDialog open={!!deleting} danger title="Delete conversation?" confirmLabel="Delete" body={<>“{deleting?.title}” and all its messages will be permanently deleted{caps.sharing ? ', and any share links to it stop working' : ''}.</>}
        onCancel={() => setDeleteFor(null)} onConfirm={() => { if (deleteFor) void chat.remove(deleteFor); setDeleteFor(null); }} />
      <Toasts />
      <span className="sr-only" aria-live="polite">{summary.total ? `${summary.connected} of ${summary.total} integrations connected` : ''}</span>
    </MotionConfig>
  );
}

function Thinking() {
  return (
    <motion.div className="msg msg-ai thinking" role="status" aria-label="DucKGP is thinking" initial={{ opacity: 0, y: 14 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -6 }}>
      <div className="msg-avatar"><Duck size={38} interactive={false} /></div>
    </motion.div>
  );
}

export default function App() {
  return <IntegrationsProvider><Shell /></IntegrationsProvider>;
}
