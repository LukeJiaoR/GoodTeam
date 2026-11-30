import { postJson, requestJson } from '../../lib/api/client';

export const getProviders = (signal) => requestJson('/api/providers', { signal });
export const getProviderUsage = (signal) => requestJson('/api/providers/usage', { signal });
export const updateProvider = (body) => postJson('/api/providers', body);
export const fetchProviderModels = (body, signal) => postJson('/api/providers/models', body, { signal });
export const testProviderProtocol = (body, signal) => postJson('/api/providers/test', body, { signal });
