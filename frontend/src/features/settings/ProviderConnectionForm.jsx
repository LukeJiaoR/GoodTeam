import { useEffect, useRef, useState } from 'react';
import Button from '../../components/ui/Button';
import { fetchProviderModels, testProviderProtocol } from './providerApi';

export default function ProviderConnectionForm({ provider, protocols, label, saving, onSave, onCancel }) {
  const [name, setName] = useState(provider?.name || '');
  const [url, setUrl] = useState(provider?.base_url || '');
  const [apiKey, setApiKey] = useState('');
  const [clearKey, setClearKey] = useState(false);
  const [selected, setSelected] = useState(provider?.protocols || [provider?.protocol || 'responses']);
  const [protocol, setProtocol] = useState(selected[0]);
  const [model, setModel] = useState(provider?.model || '');
  const [models, setModels] = useState([]);
  const [result, setResult] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const pending = useRef(null);
  const lastAddress = useRef(provider?.base_url || '');
  useEffect(() => () => pending.current?.abort(), []);

  const invalidate = () => {
    pending.current?.abort();
    setBusy(''); setResult(''); setError('');
  };
  const payload = () => ({
    id: provider?.id || '', name: name.trim(), base_url: url.trim(), protocols: selected,
    ...(apiKey || clearKey ? { api_key: clearKey ? '' : apiKey } : {}),
  });
  const check = async (action) => {
    invalidate();
    const controller = new AbortController();
    pending.current = controller;
    const input = { ...payload(), name: name.trim() || 'API', test_protocol: protocol };
    setBusy(action);
    lastAddress.current = url.trim();
    try {
      if (action === 'models') {
        const response = await fetchProviderModels(input, controller.signal);
        if (controller.signal.aborted) return;
        setModels(response.models);
        const count = response.models.length;
        const message = count === 0 ? 'modelsEmpty' : count === 1 ? 'oneModel' : 'modelsLoaded';
        setResult(label(message, { count }));
      } else {
        await testProviderProtocol({ ...input, test_model: model.trim() }, controller.signal);
        if (!controller.signal.aborted) setResult(label('tested', { protocol: label('wire.' + protocol), model: model.trim() }));
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure.message);
    } finally {
      if (!controller.signal.aborted) setBusy('');
    }
  };
  const changeTestProtocol = (value) => {
    invalidate();
    setModels([]);
    setProtocol(value);
  };
  const changePrimary = (value) => {
    setSelected([value, ...selected.slice(1).filter(item => item !== value)]);
    changeTestProtocol(value);
  };
  const toggleAdditional = (value) => {
    setSelected(selected.includes(value) ? selected.filter(item => item !== value) : [...selected, value]);
    if (protocol === value) changeTestProtocol(selected[0]);
  };
  const title = label(provider ? 'edit' : 'add');
  return <form className="provider-settings__form connection-editor" aria-label={title} onSubmit={event => {
    event.preventDefault(); invalidate(); onSave(payload());
  }}>
    <h3>{title}</h3>
    <fieldset disabled={saving}>
      <div className="provider-settings__fields">
        <label>{label('name')}<input autoFocus required maxLength={100} value={name} onChange={e => setName(e.target.value)} /></label>
        <label>{label('url')}<input required type="url" maxLength={2048} value={url} placeholder="https://api.example.com/v1" onChange={e => {
          invalidate(); setUrl(e.target.value);
          if (lastAddress.current) setApiKey('');
        }} onBlur={e => {
          if (lastAddress.current && lastAddress.current !== url.trim() && e.target.validity.valid && protocol) check('models');
        }} /></label>
        <label className="provider-settings__wide">API Key<input type="password" autoComplete="new-password" maxLength={8192}
          value={apiKey} disabled={clearKey} placeholder={label(provider?.has_api_key ? 'keyPlaceholder' : 'keyOptional')}
          onChange={e => { invalidate(); setApiKey(e.target.value); }} /></label>
        {provider?.has_api_key && <label className="connection-editor__check provider-settings__wide"><input type="checkbox" checked={clearKey}
          onChange={e => { invalidate(); setClearKey(e.target.checked); setApiKey(''); }} />{label('clearKey')}</label>}
      </div>
      <div className="provider-settings__fields connection-editor__primary">
        <label>{label('nativeProtocol')}
          <select value={selected[0]} onChange={e => changePrimary(e.target.value)}>
            {protocols.map(value => <option key={value} value={value}>{label('wire.' + value)}</option>)}
          </select>
        </label>
      </div>
      <details className="connection-editor__additional">
        <summary>{label('otherProtocols')}{selected.length > 1 && ` (${selected.length - 1})`}</summary>
        <p>{label('otherProtocolsHint')}</p>
        <div className="connection-editor__protocols">
          {protocols.filter(value => value !== selected[0]).map(value =>
            <label className="connection-editor__check" key={value}>
              <input type="checkbox" checked={selected.includes(value)} onChange={() => toggleAdditional(value)} />
              {label('wire.' + value)}
            </label>)}
        </div>
      </details>
      <fieldset className="connection-editor__test" disabled={!selected.length || !url.trim()}>
        <legend>{label('testTitle')}</legend>
        <div className="provider-settings__fields">
          {selected.length > 1 && <label>{label('testProtocol')}<select value={protocol} onChange={e => changeTestProtocol(e.target.value)}>
            {selected.map(value => <option key={value} value={value}>{label('wire.' + value)}</option>)}</select></label>}
          <label>{label('testModel')}<input list="provider-test-models" value={model} placeholder={label('modelPlaceholder')}
            onChange={e => {
              if (busy !== 'models') invalidate();
              setModel(e.target.value);
            }} /><datalist id="provider-test-models">
            {models.map(value => <option key={value} value={value} />)}</datalist></label>
        </div>
        <p>{label('testHint')}</p>
        <div className="provider-settings__actions">
          <Button variant="secondary" disabled={Boolean(busy)} onClick={() => check('models')}>{label(busy === 'models' ? 'fetchingModels' : 'fetchModels')}</Button>
          <Button variant="secondary" disabled={Boolean(busy) || !model.trim()} onClick={() => check('test')}>{label(busy === 'test' ? 'testing' : 'testTitle')}</Button>
        </div>
        {result && <p role="status">{result}</p>}{error && <p role="alert" className="provider-settings__error">{error}</p>}
      </fieldset>
      <div className="provider-settings__actions">
        <Button type="submit" disabled={!selected.length} busy={saving}>{label('save')}</Button>
        <Button variant="secondary" onClick={onCancel}>{label('cancel')}</Button>
      </div>
    </fieldset>
  </form>;
}
