import { useEffect, useRef, useState } from 'react';
import { BookOpenCheck, BrainCircuit, Search, ShieldCheck, TerminalSquare } from 'lucide-react';
import { useOutletContext, useParams, useSearchParams } from 'react-router-dom';
import './knowledgeMemory.css';
import './knowledgeCompact.css';
import MemoryEventInspector from './MemoryEventInspector';
import { isMemoryEventId } from './memoryProvenance';
import ProductError from '../../components/ui/ProductError';
import PageHeading from '../../components/ui/PageHeading';
import RepositoryOverview from '../projects/RepositoryOverview';
import useApiSnapshot from '../../hooks/useApiSnapshot';
import { knowledgeApi } from './knowledgeApi';

function updatedLabel(value, language) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat(language, { dateStyle: 'medium', timeStyle: 'short' }).format(date);
}

const VIEWS = [
  ['overview', BookOpenCheck],
  ['memory', BrainCircuit],
];

function OverviewView({ projectKey, language, t }) {
  const { data, loading, error, refresh } = useApiSnapshot(projectKey, readOverview);
  if (loading) return <p role="status">{t('product.states.loading')}</p>;
  if (error) return <ProductError error={error} onRetry={refresh} t={t} />;
  const { home, overview } = data;
  const readiness = home?.readiness || {};
  const facts = home?.facts || {};
  return (
    <div className="knowledge-overview">
      <section className="knowledge-intro" aria-label={t('knowledge.overview.title')}>
        <p className="knowledge-context-description">{t('knowledge.overview.description')}</p>
        <dl><div><dt>{t('knowledge.overview.mode')}</dt><dd>{readiness.project_mode === 'existing_project' ? t('assistant.existingProject') : readiness.project_mode === 'new_project' ? t('assistant.newProject') : readiness.project_mode || '—'}</dd></div><div><dt>{t('knowledge.overview.updated')}</dt><dd>{updatedLabel(readiness.updated_at, language)}</dd></div><div><dt>{t('knowledge.overview.provenance')}</dt><dd>{overview ? t('knowledge.overview.persisted') : t('knowledge.overview.missing')}</dd></div></dl>
      </section>
      <section className="knowledge-confirmed-facts">
        <header><span aria-hidden="true"><ShieldCheck size={19} /></span><div><h2>{t('knowledge.overview.confirmedTitle')}</h2><p>{t('knowledge.overview.confirmedDescription')}</p></div></header>
        <div className="knowledge-confirmed-grid">
          <section><h3><TerminalSquare aria-hidden="true" size={16} />{t('knowledge.overview.confirmedCommands')}</h3>{facts.confirmed_commands?.length ? <ul>{facts.confirmed_commands.map((command) => <li key={command}><code>{command}</code></li>)}</ul> : <p className="product-empty-copy">{t('knowledge.overview.noConfirmedCommands')}</p>}</section>
          <section><h3>{t('knowledge.overview.confirmedConstraints')}</h3>{facts.constraints?.length ? <ul>{facts.constraints.map((constraint) => <li key={constraint}>{constraint}</li>)}</ul> : <p className="product-empty-copy">{t('knowledge.overview.noConfirmedConstraints')}</p>}{facts.prohibited_operations ? <p><strong>{t('knowledge.overview.prohibited')}</strong> {facts.prohibited_operations}</p> : null}</section>
        </div>
      </section>
      {overview ? <RepositoryOverview artifact={overview} language={language} /> : <p className="product-empty-copy">{t('knowledge.overview.empty')}</p>}
    </div>
  );
}

function MemoryView({ projectKey, search, setSearch, language, t }) {
  const [memory, setMemory] = useState(null);
  const [eventResponse, setEventResponse] = useState(null);
  const [detailResponse, setDetailResponse] = useState(null);
  const [queryDraft, setQueryDraft] = useState({ base: search.get('memory_q') || '', text: search.get('memory_q') || '' });
  const queryTimer = useRef(null);
  const inspectorRef = useRef(null);
  const [readErrors, setReadErrors] = useState({ overview: null, events: null, detail: null });
  const [readRevision, setReadRevision] = useState(0);
  const returnFocus = useRef(null);
  const searchInput = useRef(null);
  const selected = search.get('role') || memory?.roles?.[0]?.role || '';
  const query = search.get('memory_q') || '';
  const includeExecution = search.get('execution') === 'true';
  const draftQuery = queryDraft.base === query ? queryDraft.text : query;
  const eventId = search.get('event') || '';
  // An old link can identify a different project even when its event ID matches a local record.
  const sourceAllowed = (search.get('event_project') || projectKey) === projectKey;
  const validEvent = isMemoryEventId(eventId);
  const eventsKey = JSON.stringify(['events', projectKey, selected, query, includeExecution, readRevision]);
  const detailKey = JSON.stringify(['detail', projectKey, selected, eventId, readRevision]);
  const eventsReady = eventResponse?.key === eventsKey;
  const events = eventsReady ? eventResponse.events : [];
  const eventDetail = eventId && sourceAllowed && detailResponse?.key === detailKey ? detailResponse.event : null;
  const error = Object.values(readErrors).find(item => item && !item.signal.aborted
    && [projectKey, eventsKey, detailKey].includes(item.key));
  const currentError = error?.value || null;
  const visibleError = currentError?.code === 'memory_identity_mismatch'
    ? { ...currentError, message: t('knowledge.memory.identityMismatch') } : currentError;
  const roleContext = memory?.roles?.find(item => item.role === selected);
  const updateSearch = (updates) => {
    const next = new URLSearchParams(search);
    next.set('view', 'memory');
    next.delete('event_project');
    Object.entries(updates).forEach(([key, value]) => {
      if (value) next.set(key, value); else next.delete(key);
    });
    setSearch(next);
  };
  const openEvent = (id, trigger = null) => {
    if (!isMemoryEventId(id)) return;
    if (trigger) returnFocus.current = trigger;
    globalThis.clearTimeout(queryTimer.current);
    setQueryDraft({ base: draftQuery, text: draftQuery });
    updateSearch({ memory_q: draftQuery, event: id });
  };
  const closeSource = () => {
    updateSearch({ event: '' });
    requestAnimationFrame(() => {
      if (returnFocus.current?.isConnected) returnFocus.current.focus();
      else searchInput.current?.focus();
    });
  };
  useEffect(() => {
    const controller = new AbortController();
    knowledgeApi.getMemory(projectKey, { signal: controller.signal }).then((payload) => {
      if (controller.signal.aborted) return;
      setMemory(payload);
      setReadErrors(current => ({ ...current, overview: null }));
    }).catch((caught) => { if (!controller.signal.aborted && caught.name !== 'AbortError') setReadErrors(current => ({ ...current, overview: { key: projectKey, value: caught, signal: controller.signal } })); });
    return () => controller.abort();
  }, [projectKey, readRevision]);
  useEffect(() => {
    queryTimer.current = globalThis.setTimeout(() => {
      if (draftQuery !== query) {
        setQueryDraft({ base: draftQuery, text: draftQuery });
        updateSearch({ memory_q: draftQuery, event: '' });
      }
    }, 250);
    return () => globalThis.clearTimeout(queryTimer.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draftQuery, query, search]);
  useEffect(() => {
    if (!selected) return undefined;
    const controller = new AbortController();
    knowledgeApi.getMemoryEvents(projectKey, selected, query, { signal: controller.signal, includeExecution }).then((payload) => {
      if (controller.signal.aborted) return;
      setEventResponse({ key: eventsKey, events: payload.events || [] });
      setReadErrors(current => ({ ...current, events: null }));
    }).catch((caught) => { if (!controller.signal.aborted && caught.name !== 'AbortError') setReadErrors(current => ({ ...current, events: { key: eventsKey, value: caught, signal: controller.signal } })); });
    return () => controller.abort();
  }, [projectKey, query, selected, includeExecution, eventsKey]);
  useEffect(() => {
    if (!eventId || !validEvent || !selected || !sourceAllowed) return undefined;
    const controller = new AbortController();
    knowledgeApi.getMemoryEvent(projectKey, eventId, { signal: controller.signal }).then((event) => {
      if (controller.signal.aborted) return;
      if (event?.id !== eventId || event.role !== selected
          || (event.project_key && event.project_key !== projectKey)) {
        throw Object.assign(new Error('Memory source does not match the selected event and role.'), { code: 'memory_identity_mismatch' });
      }
      setDetailResponse({ key: detailKey, event });
      setReadErrors(current => ({ ...current, detail: null }));
    }).catch((caught) => { if (!controller.signal.aborted && caught.name !== 'AbortError') setReadErrors(current => ({ ...current, detail: { key: detailKey, value: caught, signal: controller.signal } })); });
    return () => controller.abort();
  }, [eventId, projectKey, selected, validEvent, sourceAllowed, detailKey]);
  useEffect(() => {
    if (!eventDetail) return;
    inspectorRef.current?.scrollIntoView?.({ block: 'nearest' });
    inspectorRef.current?.focus?.({ preventScroll: true });
  }, [eventDetail]);
  const retryRead = () => setReadRevision(value => value + 1);
  if (!memory) return visibleError ? <ProductError error={visibleError} onRetry={retryRead} t={t} />
    : <p role="status">{t('product.states.loading')}</p>;
  if (!memory.roles?.length) return visibleError ? <ProductError error={visibleError} onRetry={retryRead} t={t} />
    : <p className="product-empty-copy">{t('knowledge.memory.empty')}</p>;
  return (
    <div className="knowledge-memory">
      <aside><header><span aria-hidden="true"><BrainCircuit size={17} /></span><h2>{t('knowledge.memory.roles')}</h2></header>{memory.roles.map((role) => <button aria-pressed={selected === role.role} className={selected === role.role ? 'is-active' : ''} key={role.role} onClick={() => updateSearch({ role: role.role, event: '' })}><strong>{role.role}</strong><small>{t('knowledge.memory.events', { count: role.event_count })}</small></button>)}</aside>
      <section className="knowledge-memory-workspace"><label className="knowledge-memory-search"><span>{t('knowledge.memory.search')}</span><div><Search aria-hidden="true" size={16} /><input ref={searchInput} type="search" value={draftQuery} onChange={(event) => setQueryDraft({ base: query, text: event.target.value })} /></div></label>
        {visibleError ? <ProductError error={visibleError} onRetry={retryRead} t={t} /> : null}
        <p className="memory-provenance__notice">{t('knowledge.memory.storageBoundary')}</p>
        {roleContext?.context_status && roleContext.context_status !== 'available' ? <p role="status" className="memory-provenance__notice">{t('knowledge.memory.contextUnavailable')} <code>{roleContext.context_status}</code>{(roleContext.context_reasons || []).map(reason => <code key={reason}> · {reason}</code>)}</p> : null}
        <label className="knowledge-memory-execution-toggle"><input type="checkbox" checked={includeExecution} onChange={event => updateSearch({ execution: event.target.checked ? 'true' : '', event: '' })} /><span>{t('knowledge.memory.includeExecution')}</span></label>
        {eventsReady && !events.length ? <p className="product-empty-copy">{t('knowledge.memory.emptyResults')}</p> : null}
        <ol className="knowledge-memory-records">{events.map((memoryEvent, index) => <li key={memoryEvent.id || index}><button aria-pressed={sourceAllowed && eventId === memoryEvent.id} className={sourceAllowed && eventId === memoryEvent.id ? 'is-active' : ''} onClick={(click) => openEvent(memoryEvent.id, click.currentTarget)}><span className="knowledge-memory-record-meta"><strong>{t(`knowledge.memory.category.${['learned', 'caveats', 'decisions', 'open_questions', 'execution'].includes(memoryEvent.category) ? memoryEvent.category : 'unclassified'}`)}</strong><time dateTime={memoryEvent.timestamp || undefined}>{updatedLabel(memoryEvent.timestamp, language)}</time></span><span className="knowledge-memory-record-body">{memoryEvent.body ?? memoryEvent.text ?? memoryEvent.summary ?? ''}</span>{memoryEvent.is_superseded ? <small>{t('knowledge.memory.superseded')}</small> : null}</button></li>)}</ol>
        {eventId && (!validEvent || !sourceAllowed) ? <p role="status">{t('knowledge.memory.sourceUnavailable')} <button type="button" onClick={closeSource}>{t('knowledge.memory.closeSource')}</button></p> : null}
        {eventId && validEvent && sourceAllowed && !eventDetail && !visibleError ? <p role="status">{t('product.states.loading')}</p> : null}
        {eventDetail ? <MemoryEventInspector elementRef={inspectorRef} event={eventDetail} projectKey={projectKey} onOpenRelated={id => openEvent(id)} onClose={closeSource} t={t} /> : null}
      </section>
    </div>
  );
}

async function readOverview(projectKey, signal) {
  const home = await knowledgeApi.getKnowledgeHome(projectKey, { signal });
  const readiness = home?.readiness;
  let overview = readiness?.artifacts?.repository_overview || readiness?.artifacts?.repository_understanding;
  if (!overview && !signal.aborted && readiness?.steps?.some(step => step.id === 'repository_understanding' && step.status === 'complete')) {
    overview = await knowledgeApi.getRepositoryUnderstanding(projectKey, { signal });
  }
  return { home, overview };
}

export default function KnowledgePage() {
  const { projectKey = '' } = useParams();
  const { language, projectName, t } = useOutletContext();
  const [search, setSearch] = useSearchParams();
  const view = VIEWS.some(([key]) => key === search.get('view')) ? search.get('view') : 'overview';
  return (
    <main id="main-content" className="product-page product-knowledge-page">
      <PageHeading compact
        eyebrow={projectName || projectKey}
        title={t('knowledge.title')}
        description={t('knowledge.description')}
      />
      <nav className="knowledge-view-switcher" aria-label={t('knowledge.views.label')}>{VIEWS.map(([item, Icon]) => <button aria-pressed={view === item} className={view === item ? 'is-active' : ''} key={item} onClick={() => { const next = new URLSearchParams(search); next.set('view', item); setSearch(next); }}><Icon aria-hidden="true" size={17} /><span>{t(`knowledge.views.${item}`)}</span></button>)}</nav>
      {view === 'overview' ? <OverviewView projectKey={projectKey} language={language} t={t} /> : null}
      {view === 'memory' ? <MemoryView key={projectKey} projectKey={projectKey} search={search} setSearch={setSearch} language={language} t={t} /> : null}
    </main>
  );
}
