import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import Button from '../../components/ui/Button';
import { fetchProviderModels } from './providerApi';

function AgentRow({ agent, settings, disabled, label, onSave }) {
  const saved = settings.active[agent.id] || '';
  const defaultModel = settings.agent_models?.[agent.id] ?? settings.providers.find(p => p.id === saved)?.model ?? '';
  const [providerId, setProviderId] = useState(saved);
  const [model, setModel] = useState(defaultModel);
  const [models, setModels] = useState([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const request = useRef(null);
  useEffect(() => () => request.current?.abort(), []);
  const protocolFor = p => p.agent_protocols[agent.id];
  const available = settings.providers.filter(p => protocolFor(p) && (!agent.requires_key || p.has_api_key));
  const selected = available.find(p => p.id === providerId);
  const protocol = selected && protocolFor(selected);
  const workerOnly = Boolean(agent.manager && saved && !Object.hasOwn(settings.agent_models || {}, agent.id));
  const dirty = workerOnly || saved !== providerId || Boolean(providerId && model !== defaultModel);
  const loadModels = async () => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true); setError('');
    try {
      const result = await fetchProviderModels({ id: providerId, test_protocol: protocol }, controller.signal);
      if (!controller.signal.aborted) setModels(result.models);
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure.message);
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  };
  return <form className="agent-connection" aria-label={agent.name} onSubmit={event => {
    event.preventDefault(); onSave({ id: providerId, agent: agent.id, model: providerId ? model.trim() : '' });
  }}>
    <div className="agent-connection__identity"><strong>{agent.name}</strong>
      <small>{(protocol ? [protocol] : agent.protocols).map(p => label('wire.' + p)).join(' / ')}</small>
    </div>
    <fieldset disabled={disabled} className="agent-connection__fields">
      <label className="agent-connection__select"><span className="sr-only">{label('agentProvider', { agent: agent.name })}</span>
        <select value={providerId} onChange={e => {
          request.current?.abort(); setLoading(false); setError(''); setModels([]);
          const next = available.find(p => p.id === e.target.value);
          setProviderId(e.target.value); setModel(e.target.value === saved ? defaultModel : next?.model || '');
        }}>
          <option value="">{label('localAgent')}</option>
          {available.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
      </label>
      {selected && <div className="agent-connection__model"><label><span className="sr-only">{label('agentModel', { agent: agent.name })}</span>
        <input list={'models-' + agent.id} maxLength={200} value={model} placeholder={label('model')}
          onChange={e => setModel(e.target.value)} /></label>
        <datalist id={'models-' + agent.id}>{models.map(value => <option key={value} value={value} />)}</datalist>
        <Button variant="secondary" disabled={loading} onClick={loadModels}>{label(loading ? 'fetchingModels' : 'fetchModels')}</Button>
      </div>}
      {workerOnly && <p>{label('applyManager')}</p>}
      {dirty && <Button type="submit">{label('saveAgent')}</Button>}
      {error && <p role="alert" className="provider-settings__error">{error}</p>}
    </fieldset>
  </form>;
}

export default function AgentConnections({ settings, disabled, label, onSave }) {
  return <>
    <div className="agent-connections__rows">
      {settings.agents.map(agent => <AgentRow key={agent.id + ':' + (settings.active[agent.id] || '') + ':' + (settings.agent_models?.[agent.id] ?? '')}
        agent={agent} settings={settings} disabled={disabled} label={label} onSave={onSave} />)}
    </div>
    <Link className="settings-text-link" to="?section=providers">{label('manageProviders')}</Link>
  </>;
}
