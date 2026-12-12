import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { TimelineItem } from './ConversationTimeline';
import ProjectConversation from './ProjectConversation';
import { translate } from '../../../i18n';

describe('ConversationTimeline', () => {
  const t = (key, params) => translate('en', key, params);

  it('renders a compact system chip when an event has no extra details', () => {
    const item = {
      id: 'event-1',
      actor: 'system',
      event: 'progress',
      created_at: '2026-11-10T01:00:00Z',
    };
    const { container } = render(
      <ol>
        <TimelineItem item={item} language="en" t={t} />
      </ol>,
    );

    expect(screen.getByText('The team state changed.')).toBeInTheDocument();
    expect(container.querySelector('.team-system-card')).toBeNull();
    expect(container.querySelector('.team-manager-system-chip')).not.toBeNull();
  });

  it('preserves the blocked Worker receipt and PR evidence in an old system event', () => {
    const item = {
      id: 'event-2',
      actor: 'manager',
      event: 'work_retry_blocked',
      created_at: '2026-11-10T01:05:00Z',
      details: {
        phase: 'blocked',
        transition: 'worker_retry_blocked',
        pr_number: 42,
        gate: 'independent_review',
        ci_state: 'failed',
        attempt_count: 2,
        task_ids: ['TASK-1', 'TASK-2'],
      },
      refs: ['run-abc'],
      content: 'Worker command failed: test --unit',
    };
    const { container } = render(
      <ol>
        <TimelineItem item={item} language="en" t={t} />
      </ol>,
    );

    const card = container.querySelector('.team-system-card');
    expect(card).not.toBeNull();
    expect(container.querySelector('.team-manager-system-chip')).toHaveAttribute('data-tone', 'warning');
    fireEvent.click(card.querySelector('summary'));
    expect(container.querySelector('.team-system-tag')).toHaveTextContent('#42');
    const details = container.querySelector('.team-system-card__params');
    expect(details).toBeVisible();
    const fields = within(details);
    expect(fields.getByText('Transition').nextElementSibling).toHaveTextContent('worker_retry_blocked');
    expect(fields.getByText('Gate').nextElementSibling).toHaveTextContent('independent_review');
    expect(fields.getByText('CI').nextElementSibling).toHaveTextContent('failed');
    expect(fields.getByText('Attempts').nextElementSibling).toHaveTextContent('2');
    expect(fields.getByText('Refs').nextElementSibling).toHaveTextContent('run-abc');
    expect(screen.getByText(item.content)).toBeVisible();
  });

  it('renders user messages with markdown and correct metadata flow', () => {
    const item = {
      id: 'user-1',
      actor: 'user',
      content: 'Please **review** the PR `#42` and verify `vitest` passes.',
      created_at: '2026-11-10T01:10:00Z',
    };
    const { container } = render(
      <ol>
        <TimelineItem item={item} language="en" t={t} />
      </ol>,
    );

    expect(screen.getByText('review')).toBeInTheDocument();
    expect(screen.getByText('vitest')).toBeInTheDocument();
    expect(container.querySelector('.conversation-message-time')).not.toBeNull();
  });

  it('keeps a historical inventory and its coverage visible in the project conversation', () => {
    const rawInventory = 'Stack: React, Python\nEntry points: frontend/src/main.jsx, src/server.py\nCommands: npm run build\nRisks: Repository scan reached the bounded entry limit; deeper indexing is recommended.';
    const item = {
      id: 'understanding-1',
      actor: 'task_assistant',
      event: 'project_understanding_incomplete',
      content: rawInventory,
      details: {
        inventory_scan: { complete: false, files_seen: 200, directories_seen: 15, snapshot_omitted_files: 4 },
      },
      created_at: '2026-11-10T01:12:00Z',
    };
    render(<ProjectConversation projectKey="APP" timeline={[item]} language="en" t={t} />);
    expect(screen.getAllByText(/Stack: React, Python.*Commands: npm run build.*bounded entry limit/)).toHaveLength(1);
    expect(screen.getByText('Coverage incomplete: 200 files, 15 directories enumerated; 4 files omitted by snapshot safety limits.')).toBeVisible();
    expect(screen.getByText(/It does not establish code semantics/)).toBeVisible();
  });

  it('keeps full system event summary and budget limits accessible in card', () => {
    const item = {
      id: 'event-continuation',
      actor: 'system',
      event: 'project_continuation_authorized',
      details: {
        task_ids: ['APP-101', 'APP-102', 'APP-103'],
        max_batches: 5,
        max_manager_calls: 10,
      },
      created_at: '2026-11-10T01:15:00Z',
    };
    const { container } = render(
      <ol>
        <TimelineItem item={item} language="en" t={t} />
      </ol>,
    );

    const card = container.querySelector('.team-system-card');
    expect(card).not.toBeNull();

    // The chip text has the full summary in title attribute
    const chipText = container.querySelector('.team-manager-system-chip__text');
    expect(chipText).toHaveAttribute('title');
    expect(chipText.getAttribute('title')).toContain('APP-101, APP-102, APP-103');
    expect(chipText.getAttribute('title')).toContain('Batch limit: 5');
    expect(chipText.getAttribute('title')).toContain('Manager call limit: 10');

    // The expanded card body renders the complete summary text and budget parameters
    expect(container.querySelector('.team-system-card__summary-text')).toHaveTextContent('APP-101, APP-102, APP-103');
    expect(container.querySelector('.team-system-card__params')).toHaveTextContent('5');
    expect(container.querySelector('.team-system-card__params')).toHaveTextContent('10');
  });
});
