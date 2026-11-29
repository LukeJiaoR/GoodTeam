import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { translate } from '../../../i18n';
import ProjectConversation from './ProjectConversation';

const t = key => key;

test('streamed response leaves input available and stops the selected request', async () => {
  const send = vi.fn().mockResolvedValue({ accepted: true });
  const action = vi.fn().mockResolvedValue({ session: {} });
  render(<ProjectConversation projectKey="DEMO" language="en" t={t} timeline={[]}
    onStart={send} onAssistantAction={action} assistantBusy=""
    assistantState={{ assistant_requests: { current: {
      status: 'running', phase: 'model', attempt: 2, stream_text: 'The Reviewer is checking the patch.',
      activity: 'Inspecting the current task', started_at: new Date().toISOString(),
    } } }} />);
  expect(screen.getByText('The Reviewer is checking the patch.')).toBeVisible();
  const input = screen.getByRole('textbox', { name: 'work.taskAssistant.message' });
  fireEvent.change(input, { target: { value: 'Prioritize the failed test.' } });
  const button = screen.getByRole('button', { name: 'work.taskAssistant.send' });
  expect(button).toBeEnabled();
  fireEvent.click(button);
  await waitFor(() => expect(send).toHaveBeenCalledWith('Prioritize the failed test.'));
  fireEvent.click(screen.getByRole('button', { name: 'assistant.project.stopResponse' }));
  await waitFor(() => expect(action).toHaveBeenCalledWith({
    action: 'stop_manager_request', message_id: 'current', expected_attempt: 2,
  }));
});

test('Manager choices submit one reply and remain editable after a failed delivery', async () => {
  const send = vi.fn().mockResolvedValueOnce(false).mockResolvedValue({ accepted: true });
  const question = { id: 'questions', actor: 'task_assistant', event: 'conversation_replied', content: [
    '先确认改编范围。',
    '1. **输入粒度**：第一版只吃"单章/片段"，还是直接冲整本书？',
    '',
    '2. **输出深度**：只要"分场景大纲"，还是要写到可直接拍的"完整场景对白"？',
    '3. **改编策略**：严格忠实原文（少删改），还是允许为可拍性做较大压缩重组？',
    '4. **人工介入**：是需要每一步都让人确认，还是一次性出稿再人工改？',
  ].join('\n') };
  const view = timeline => <ProjectConversation projectKey="DEMO" language="zh-CN"
    t={(key, params) => translate('zh-CN', key, params)} timeline={timeline} onStart={send} />;
  const { rerender } = render(view([question]));
  expect(screen.getByText('先确认改编范围。')).toBeVisible();
  expect(screen.getAllByRole('radio')).toHaveLength(8);
  const submit = screen.getByRole('button', { name: '提交选择' });
  fireEvent.click(submit);
  expect(send).not.toHaveBeenCalled();
  for (const answer of ['第一版只吃"单章/片段"', '要写到可直接拍的"完整场景对白"', '严格忠实原文（少删改）', '一次性出稿再人工改']) {
    fireEvent.click(screen.getByRole('radio', { name: answer }));
  }
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(submit);
  await screen.findByText('提交尚未确认，已保留你的回答，可重试。');
  rerender(view([question, { id: 'reply', actor: 'user', delivery_status: 'unconfirmed', content: send.mock.calls[0][0] }]));
  expect(screen.getByRole('radio', { name: '一次性出稿再人工改' })).toBeChecked();
  fireEvent.click(submit);
  await screen.findByText('选择已发送');
  const expected = '1. 输入粒度：第一版只吃"单章/片段"\n2. 输出深度：要写到可直接拍的"完整场景对白"\n3. 改编策略：严格忠实原文（少删改）\n4. 人工介入：一次性出稿再人工改';
  expect(send.mock.calls).toEqual([[expected], [expected]]);
  rerender(view([question, { id: 'reply', actor: 'user', content: expected }]));
  expect(screen.queryByRole('radio')).not.toBeInTheDocument();
});

test('only a current Manager question list offers submission', () => {
  const content = '1. **Which draft should we prepare?**\n   - Outline\n   - Complete scenes';
  const manager = { id: 'manager', actor: 'task_assistant', event: 'conversation_replied', content };
  const view = (item, readOnly = false) => <ProjectConversation projectKey="DEMO" language="en" t={t}
    onStart={vi.fn()} mission={{ read_only: readOnly }} timeline={[item]} />;
  const { rerender } = render(view(manager));
  expect(screen.getByRole('group', { name: 'Which draft should we prepare?' })).toBeVisible();
  expect(screen.getByRole('radio', { name: 'Outline' })).not.toBeChecked();
  for (const snapshot of [view({ ...manager, actor: 'user' }), view(manager, true),
    view({ ...manager, content: '1. **Plan**\n   - Read the chapter\n   - Draft the scenes' })]) {
    rerender(snapshot);
    expect(screen.queryByRole('radio')).not.toBeInTheDocument();
    expect(screen.getAllByRole('listitem').length).toBeGreaterThan(1);
  }
});
