import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';
import DirectoryPickerModal from './DirectoryPickerModal';

afterEach(() => vi.unstubAllGlobals());

test('a late create-folder response keeps the directory the user navigated to', async () => {
  const mkdir = Promise.withResolvers();
  const fetchDirectory = vi.fn(async (url) => {
    if (url === '/api/fs/mkdir') return mkdir.promise;
    const path = new URL(url, 'http://localhost').searchParams.get('path');
    const entries = path === '/start' ? [{ name: 'other', path: '/start/other', is_dir: true }] : [];
    return Response.json({ path, parent: '/start', entries });
  });
  vi.stubGlobal('fetch', fetchDirectory);
  const onSelect = vi.fn();
  render(<DirectoryPickerModal initialPath="/start" onSelect={onSelect} onClose={() => {}} />);
  const other = await screen.findByRole('button', { name: 'other' });
  fireEvent.change(screen.getByLabelText('New folder name'), { target: { value: 'created' } });
  fireEvent.click(screen.getByRole('button', { name: 'New folder', exact: true }));
  expect(fetchDirectory).toHaveBeenCalledWith('/api/fs/mkdir', expect.anything());

  fireEvent.click(other);
  await screen.findByText('/start/other', { exact: true });
  await act(async () => mkdir.resolve(Response.json({ path: '/start/created' })));
  fireEvent.click(screen.getByRole('button', { name: 'Select this folder' }));
  expect(onSelect).toHaveBeenCalledWith('/start/other');
});
