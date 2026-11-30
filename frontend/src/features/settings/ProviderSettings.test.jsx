import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import userEvent from '@testing-library/user-event';
import { expect, test, vi } from 'vitest';
import { en } from '../../i18n/locales/en';
import ProviderSettings from './ProviderSettings';
import { fetchProviderModels, getProviders, getProviderUsage, testProviderProtocol, updateProvider } from './providerApi';

vi.mock('./providerApi', () => ({
  getProviders: vi.fn(), getProviderUsage: vi.fn(), updateProvider: vi.fn(), fetchProviderModels: vi.fn(), testProviderProtocol: vi.fn(),
}));
const t = (key, values = {}) => Object.entries(values).reduce(
  (text, [name, value]) => text.replaceAll(`{{${name}}}`, value), en[key] || key,
);

const protocols = ['responses', 'chat_completions', 'anthropic', 'gemini'];
const agents = [
  { id: 'codex', name: 'Codex', protocols: ['responses'], requires_key: false },
  { id: 'claude', name: 'Claude Code', protocols: ['anthropic'], requires_key: true },
  { id: 'pi', name: 'Pi', protocols: ['responses', 'anthropic'], requires_key: true },
];
function panel(section) {
  return <MemoryRouter><ProviderSettings key={section} section={section} t={t} /></MemoryRouter>;
}

test('tests and saves a shared endpoint, assigns compatible agents independently and preserves key boundaries', async () => {
  const user = userEvent.setup();
  let state = { configured: true, revision: 0, providers: [], active: {}, agent_models: {}, agents, protocols };
  getProviders.mockImplementation(async () => state);
  getProviderUsage.mockResolvedValue({ totals: { invocations: 3, reported_invocations: 2, total_tokens: 210 }, by_model: [] });
  fetchProviderModels.mockResolvedValue({ models: ['model-a', 'model-b'] });
  testProviderProtocol.mockResolvedValue({ verified: true });
  updateProvider.mockImplementation(async request => {
    state = { ...state, revision: state.revision + 1 };
    if (request.action === 'save') state.providers = [{ id: 'shared', name: request.name,
      protocol: request.protocols[0], protocols: request.protocols, agent_protocols: {
        codex: 'responses', claude: 'anthropic', pi: 'anthropic',
      }, base_url: request.base_url, model: '', has_api_key: true }];
    if (request.action === 'activate') {
      state.active = { ...state.active, [request.agent]: request.id };
      state.agent_models = { ...state.agent_models, [request.agent]: request.model };
    }
    return state;
  });
  const page = render(panel('providers'));
  await user.click(await screen.findByRole('button', { name: 'Add provider' }));
  await user.type(screen.getByLabelText('Provider name'), 'Gateway');
  await user.type(screen.getByLabelText('Base URL'), 'https://api.example.com/v1');
  await user.type(screen.getByLabelText('API Key', { exact: true }), 'fixture-key');
  await user.selectOptions(screen.getByLabelText('Native API protocol'), 'anthropic');
  await user.click(screen.getByText('Additional compatible protocols'));
  await user.click(screen.getByRole('checkbox', { name: 'OpenAI Responses' }));
  await user.click(screen.getByRole('button', { name: 'Fetch models' }));
  expect(await screen.findByText(/2 models available/)).toBeVisible();
  await user.type(screen.getByLabelText('Test model'), 'model-a');
  await user.click(screen.getByRole('button', { name: 'Test protocol' }));
  expect(await screen.findByText('Anthropic Messages responded for model-a.')).toBeVisible();
  expect(testProviderProtocol.mock.lastCall[0]).toMatchObject({ test_model: 'model-a', test_protocol: 'anthropic' });
  await user.click(screen.getByRole('button', { name: 'Save provider' }));
  await screen.findByRole('article', { name: 'Gateway' });
  expect(updateProvider.mock.lastCall[0]).not.toHaveProperty('model');
  expect(updateProvider.mock.lastCall[0].protocols).toEqual(['anthropic', 'responses']);

  page.rerender(panel('agents'));
  for (const [agent, model] of [['Codex', 'model-a'], ['Claude Code', 'model-b']]) {
    const row = within(await screen.findByRole('form', { name: agent }));
    await user.selectOptions(row.getByLabelText(agent + ' provider'), 'shared');
    await user.type(row.getByLabelText(agent + ' default model'), model);
    await user.click(row.getByRole('button', { name: 'Save selection' }));
  }
  expect(state.active).toEqual({ codex: 'shared', claude: 'shared' });
  expect(state.agent_models).toEqual({ codex: 'model-a', claude: 'model-b' });
  expect(screen.getByLabelText('Pi provider')).toHaveValue('');

  page.rerender(panel('providers'));
  await user.click(await screen.findByRole('button', { name: 'Edit provider' }));
  expect(screen.getByLabelText('API Key', { exact: true })).toHaveValue('');
  await user.click(screen.getByRole('button', { name: 'Fetch models' }));
  expect(fetchProviderModels.mock.lastCall[0]).not.toHaveProperty('api_key');
  fetchProviderModels.mockRejectedValueOnce(new Error('Address unavailable'));
  const address = screen.getByLabelText('Base URL');
  await user.clear(address);
  await user.type(address, 'https://api.example.com/v2');
  await user.tab();
  expect(await screen.findByText('Address unavailable')).toBeVisible();
  expect(fetchProviderModels.mock.lastCall[0]).toMatchObject({ base_url: 'https://api.example.com/v2' });
  expect(fetchProviderModels.mock.lastCall[0]).not.toHaveProperty('api_key');
  page.rerender(panel('usage'));
  expect(await screen.findByText('210')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Add provider' })).toBeNull();
});

test('selects an embedding model on a saved connection without switching the coding provider', async () => {
  const user = userEvent.setup();
  let state = { configured: true, revision: 3, active: { codex: 'coding' }, embeddings: null,
    providers: [{ id: 'coding', name: 'Coding API', model: 'coding-model', protocols: ['responses'], base_url: 'https://coding.example/v1' },
      { id: 'local', name: 'Local embeddings', model: '', protocols: ['anthropic', 'chat_completions'], base_url: 'http://localhost:11434/v1' }] };
  getProviders.mockResolvedValue(state);
  getProviderUsage.mockResolvedValue({ totals: { invocations: 0, reported_invocations: 0 }, by_model: [] });
  fetchProviderModels.mockResolvedValue({ models: ['multilingual-embedding'] });
  updateProvider.mockImplementation(async (request) => {
    state = { ...state, revision: state.revision + 1, embeddings: request.provider_id
      ? { provider_id: request.provider_id, model: request.model } : null };
    return state;
  });
  render(panel('memory'));
  let form = await screen.findByRole('form', { name: 'Project memory retrieval' });
  await user.selectOptions(within(form).getByLabelText('Memory provider'), 'local');
  await user.click(within(form).getByRole('button', { name: 'Fetch models' }));
  expect(fetchProviderModels).toHaveBeenLastCalledWith({ id: 'local', test_protocol: 'chat_completions' });
  await user.type(within(form).getByLabelText('Embedding model'), 'multilingual-embedding');
  await user.click(within(form).getByRole('button', { name: 'Save memory retrieval' }));
  await screen.findByText(en['providers.memorySaved']);
  expect(updateProvider.mock.lastCall[0]).toEqual({ action: 'configure_embeddings', expected_revision: 3,
    provider_id: 'local', model: 'multilingual-embedding' });
  expect(state.active).toEqual({ codex: 'coding' });
  form = screen.getByRole('form', { name: 'Project memory retrieval' });
  await user.selectOptions(within(form).getByLabelText('Memory provider'), '');
  await user.click(within(form).getByRole('button', { name: 'Save memory retrieval' }));
  await screen.findByText(en['providers.memorySaved']);
  expect(updateProvider.mock.lastCall[0].provider_id).toBe('');
  expect(state.active).toEqual({ codex: 'coding' });
});
