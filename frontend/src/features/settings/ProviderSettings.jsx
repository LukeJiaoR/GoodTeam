/**
 * [INPUT]: 服务商配置、Agent 默认连接和用量 API。
 * [OUTPUT]: 设置分类中的连接、Agent、记忆或用量面板。
 * [POS]: 各分类按需读取数据，共用同一份服务商配置。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import { useEffect, useState } from 'react';
import { Plus, RefreshCw } from 'lucide-react';
import Button from '../../components/ui/Button';
import AgentConnections from './AgentConnections';
import ProviderConnectionForm from './ProviderConnectionForm';
import { fetchProviderModels, getProviders, getProviderUsage, updateProvider } from './providerApi';
import './providerSettings.css';
import './settingsCompact.css';

const number = value => value == null ? '—' : new Intl.NumberFormat().format(value);
const embeddingProtocol = provider => provider.protocols.find(protocol => ['responses', 'chat_completions'].includes(protocol));

function MemoryRetrievalSettings({ settings, disabled, label, onSave }) {
  const [providerId, setProviderId] = useState(settings.embeddings?.provider_id || '');
  const [model, setModel] = useState(settings.embeddings?.model || '');
  const [models, setModels] = useState([]);
  const [fetching, setFetching] = useState(false);
  const [error, setError] = useState('');
  const fetchModels = async () => {
    setFetching(true); setError('');
    const provider = settings.providers.find(item => item.id === providerId);
    try { setModels((await fetchProviderModels({ id: providerId, test_protocol: embeddingProtocol(provider) })).models); }
    catch (failure) { setError(failure.message); }
    finally { setFetching(false); }
  };
  return <form className="provider-settings__form" aria-label={label('memoryTitle')} onSubmit={(event) => {
    event.preventDefault(); onSave({ provider_id: providerId, model });
  }}>
    <fieldset disabled={disabled || fetching}>
      <div className="provider-settings__fields">
        <label>{label('memoryProvider')}<select value={providerId} onChange={(event) => {
          setProviderId(event.target.value); setModel(''); setModels([]); setError('');
        }}><option value="">{label('memoryDisabled')}</option>{settings.providers.filter(embeddingProtocol).map(provider =>
          <option key={provider.id} value={provider.id}>{provider.name}</option>)}</select></label>
        <label>{label('embeddingModel')}<input required={Boolean(providerId)} disabled={!providerId} maxLength={200} list="memory-embedding-models" value={model} placeholder={label('modelPlaceholder')} onChange={(event) => setModel(event.target.value)} /><datalist id="memory-embedding-models">{models.map((value) => <option key={value} value={value} />)}</datalist></label>
      </div>
      {providerId ? <p><small>{label('memoryDataHint')}</small></p> : null}
      {error ? <p className="provider-settings__error" role="alert">{error}</p> : null}
      <div className="provider-settings__actions">
        <button type="submit" className="product-button">{label('saveMemory')}</button>
        <button type="button" className="product-button product-button--secondary" disabled={!providerId} onClick={fetchModels}>{label(fetching ? 'fetchingModels' : 'fetchModels')}</button>
      </div>
    </fieldset>
  </form>;
}

function Usage({ usage, label }) {
  return <div className="provider-settings__usage">
      <dl className="provider-settings__totals">{['total_tokens', 'input_tokens', 'cached_input_tokens', 'output_tokens'].map((key) => <div key={key}><dt>{label(key)}</dt><dd>{number(usage.totals[key])}</dd></div>)}</dl>
      <p>{label('coverage', { reported: usage.totals.reported_invocations, total: usage.totals.invocations })}</p>
      {usage.by_model.length ? <div className="provider-settings__table"><table><caption className="sr-only">{label('usage')}</caption><thead><tr>{['provider', 'modelName', 'invocations', 'input_tokens', 'cached_input_tokens', 'output_tokens'].map((key) => <th scope="col" key={key}>{label(key)}</th>)}</tr></thead><tbody>{usage.by_model.map((row) => <tr key={`${row.provider_id}:${row.model}`}><th scope="row">{row.provider_name}</th><td>{row.model}</td><td>{row.reported_invocations}/{row.invocations}</td><td>{number(row.input_tokens)}</td><td>{number(row.cached_input_tokens)}</td><td>{number(row.output_tokens)}</td></tr>)}</tbody></table></div> : <p>{label('usageEmpty')}</p>}
  </div>;
}

const titles = { providers: 'title', agents: 'agentsTitle', memory: 'memoryTitle', usage: 'usage' };
const hints = { providers: 'description', agents: 'agentsHint', memory: 'memoryHint', usage: 'usageHint' };

export default function ProviderSettings({ t, section }) {
  const [settings, setSettings] = useState(null);
  const [usage, setUsage] = useState(null);
  const [editor, setEditor] = useState(null);
  const [pending, setPending] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [deleting, setDeleting] = useState('');
  const [refresh, setRefresh] = useState(0);
  const label = (key, values) => t('providers.' + key, values);
  useEffect(() => {
    const controller = new AbortController();
    const loadUsage = section === 'usage';
    (loadUsage ? getProviderUsage : getProviders)(controller.signal).then(data => {
      if (!controller.signal.aborted) {
        if (loadUsage) setUsage(data);
        else setSettings(data);
      }
    }).catch(failure => { if (!controller.signal.aborted) setError(failure.message); });
    return () => controller.abort();
  }, [refresh, section]);
  const reload = () => {
    setEditor(null); setDeleting('');
    setNotice(''); setError(''); setSettings(null); setUsage(null); setRefresh(value => value + 1);
  };
  const mutate = async (action, input) => {
    setPending(action); setNotice(''); setError('');
    try {
      const data = await updateProvider({ action, expected_revision: settings.revision, ...input });
      setSettings(data); setDeleting('');
      if (action === 'save') setEditor(null);
      setNotice(label({ save: 'saved', activate: 'activated', delete: 'deleted', configure_embeddings: 'memorySaved' }[action]));
    } catch (failure) { setError(failure.message); }
    finally { setPending(''); }
  };
  const disabled = Boolean(pending) || !settings?.configured;
  const loaded = section === 'usage' ? usage : settings;
  return <section className="studio-settings-section provider-settings provider-settings--compact" aria-labelledby="settings-panel-title">
    <div className="provider-settings__heading">
      <header><div><h2 id="settings-panel-title">{label(titles[section])}</h2><p>{label(hints[section])}</p></div></header>
      <div className="provider-settings__toolbar">
        <Button variant="secondary" disabled={Boolean(pending)} onClick={reload} aria-label={label('refresh')} title={label('refresh')}><RefreshCw size={15} aria-hidden="true" /></Button>
        {section === 'providers' && !editor && <Button disabled={disabled} onClick={() => { setEditor({}); setNotice(''); setError(''); }}><Plus size={15} aria-hidden="true" />{label('add')}</Button>}
      </div>
    </div>
    {!loaded && !error && <p role="status">{label('loading')}</p>}
    {settings && !settings.configured && <p role="status">{label('databaseRequired')}</p>}
    {error && <p className="provider-settings__error" role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {section === 'providers' && settings && <>
      {editor ? <ProviderConnectionForm key={editor.id || 'new'} provider={editor.id ? editor : null}
        protocols={settings.protocols} label={label} saving={Boolean(pending)} onSave={values => mutate('save', values)} onCancel={() => setEditor(null)} />
      : settings.providers.length === 0 ? <p className="provider-settings__empty">{label('empty')}</p>
      : <div className="provider-settings__list">{settings.providers.map(provider => <article key={provider.id} className="provider-settings__connection" aria-label={provider.name}>
        <div className="provider-settings__identity"><strong>{provider.name}</strong><p>{provider.base_url}</p>
          <small>{(provider.protocols || [provider.protocol]).map(p => label('wire.' + p)).join(' / ')}</small></div>
        <div className="provider-settings__actions">
          <Button variant="secondary" disabled={disabled} onClick={() => { setEditor(provider); setDeleting(''); setNotice(''); setError(''); }}>{label('edit')}</Button>
          <button type="button" className="provider-settings__text-button" disabled={disabled || Object.values(settings.active).includes(provider.id) || settings.embeddings?.provider_id === provider.id}
            onClick={() => setDeleting(provider.id)}>{label('delete')}</button>
        </div>
        {deleting === provider.id && <div className="provider-settings__delete"><p>{label('deleteHint')}</p>
          <Button disabled={disabled} onClick={() => mutate('delete', { id: provider.id })}>{label('confirmDelete')}</Button>
          <Button variant="secondary" onClick={() => setDeleting('')}>{label('cancel')}</Button></div>}
      </article>)}</div>}
    </>}
    {section === 'agents' && settings && <AgentConnections settings={settings} disabled={disabled} label={label} onSave={fields => mutate('activate', fields)} />}
    {section === 'memory' && settings && <MemoryRetrievalSettings key={settings.revision} settings={settings} disabled={disabled} label={label}
      onSave={fields => mutate('configure_embeddings', fields)} />}
    {section === 'usage' && usage && <Usage usage={usage} label={label} />}
  </section>;
}
