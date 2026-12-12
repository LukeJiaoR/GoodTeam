/**
 * [INPUT]: 服务商配置与 Agent 默认连接。
 * [OUTPUT]: API 连接和 Agent 默认模型设置。
 * [POS]: 各分类按需读取数据，共用同一份服务商配置。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import { useEffect, useState } from 'react';
import { Plus, RefreshCw } from 'lucide-react';
import Button from '../../components/ui/Button';
import AgentConnections from './AgentConnections';
import ProviderConnectionForm from './ProviderConnectionForm';
import { getProviders, updateProvider } from './providerApi';
import './providerSettings.css';
import './settingsCompact.css';

const titles = { providers: 'title', agents: 'agentsTitle' };
const hints = { providers: 'description', agents: 'agentsHint' };

export default function ProviderSettings({ t, section }) {
  const [settings, setSettings] = useState(null);
  const [editor, setEditor] = useState(null);
  const [pending, setPending] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [deleting, setDeleting] = useState('');
  const [refresh, setRefresh] = useState(0);
  const label = (key, values) => t('providers.' + key, values);
  useEffect(() => {
    const controller = new AbortController();
    getProviders(controller.signal).then(data => {
      if (!controller.signal.aborted) setSettings(data);
    }).catch(failure => { if (!controller.signal.aborted) setError(failure.message); });
    return () => controller.abort();
  }, [refresh, section]);
  const reload = () => {
    setEditor(null); setDeleting('');
    setNotice(''); setError(''); setSettings(null); setRefresh(value => value + 1);
  };
  const mutate = async (action, input) => {
    setPending(action); setNotice(''); setError('');
    try {
      const data = await updateProvider({ action, expected_revision: settings.revision, ...input });
      setSettings(data); setDeleting('');
      if (action === 'save') setEditor(null);
      setNotice(label({ save: 'saved', activate: 'activated', delete: 'deleted' }[action]));
    } catch (failure) { setError(failure.message); }
    finally { setPending(''); }
  };
  const disabled = Boolean(pending) || !settings?.configured;
  return <section className="studio-settings-section provider-settings provider-settings--compact" aria-labelledby="settings-panel-title">
    <div className="provider-settings__heading">
      <header><div><h2 id="settings-panel-title">{label(titles[section])}</h2><p>{label(hints[section])}</p></div></header>
      <div className="provider-settings__toolbar">
        <Button variant="secondary" disabled={Boolean(pending)} onClick={reload} aria-label={label('refresh')} title={label('refresh')}><RefreshCw size={15} aria-hidden="true" /></Button>
        {section === 'providers' && !editor && <Button disabled={disabled} onClick={() => { setEditor({}); setNotice(''); setError(''); }}><Plus size={15} aria-hidden="true" />{label('add')}</Button>}
      </div>
    </div>
    {!settings && !error && <p role="status">{label('loading')}</p>}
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
          <button type="button" className="provider-settings__text-button" disabled={disabled || Object.values(settings.active).includes(provider.id)}
            onClick={() => setDeleting(provider.id)}>{label('delete')}</button>
        </div>
        {deleting === provider.id && <div className="provider-settings__delete"><p>{label('deleteHint')}</p>
          <Button disabled={disabled} onClick={() => mutate('delete', { id: provider.id })}>{label('confirmDelete')}</Button>
          <Button variant="secondary" onClick={() => setDeleting('')}>{label('cancel')}</Button></div>}
      </article>)}</div>}
    </>}
    {section === 'agents' && settings && <AgentConnections settings={settings} disabled={disabled} label={label} onSave={fields => mutate('activate', fields)} />}
  </section>;
}
