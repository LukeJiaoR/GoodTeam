import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, test, vi } from 'vitest';
import GitCloneStatus from './GitCloneStatus';

test('shows observed progress and addresses stop and retry to the original checkout', async () => {
  const user = userEvent.setup();
  const onStop = vi.fn();
  const onRetry = vi.fn();
  const receipt = {
    request_id: 'entry-stockroom', source: 'https://github.com/example/inventory.git',
    root: '/tmp/stockroom', status: 'cloning',
  };
  const view = (changes, language = 'en') => (
    <GitCloneStatus receipt={{ ...receipt, ...changes }} language={language} onStop={onStop} onRetry={onRetry} />
  );
  const { rerender } = render(view({}));
  expect(screen.getByRole('progressbar')).not.toHaveAttribute('value');
  rerender(view({ progress: { phase: 'Receiving objects', percent: 41 } }));
  expect(screen.getByRole('progressbar', { name: 'Receiving objects' })).toHaveAttribute('value', '41');
  await user.click(screen.getByRole('button', { name: 'Stop clone' }));
  expect(onStop).toHaveBeenCalledWith('entry-stockroom');
  rerender(view({ status: 'failed', error: 'clone_auth_required' }, 'zh-CN'));
  expect(screen.getByText(/Git 凭据管理器/)).toBeVisible();
  await user.click(screen.getByRole('button', { name: '重试克隆' }));
  expect(onRetry).toHaveBeenCalledWith('entry-stockroom');
  const revision = '8'.repeat(40);
  rerender(view({ status: 'cloned', branch: 'inventory', revision }));
  for (const value of [receipt.source, receipt.root, 'inventory', revision]) {
    expect(screen.getByText(value)).toBeVisible();
  }
  expect(screen.queryByRole('button')).toBeNull();
});
