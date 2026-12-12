import { describe, expect, it, vi } from 'vitest';
import { currentWorkContext, focusWorkContext } from './currentWorkContext.js';

const t = (key) => key;
const workspace = { schema_version: 'team_workspace.v1', mission: { project_key: 'A', status: 'working', source: 'project_batch' } };
const projectAssistant = { schema_version: 'project_assistant.v1', project_key: 'A' };
const context = (overrides = {}) => currentWorkContext({ workspace, projectAssistant, projectKey: 'A', title: 'Keep APIs stable', t, ...overrides });

describe('current work presentation', () => {
  it('uses execution truth, not a completed message or percentage', () => {
    expect(context()).toMatchObject({ status: 'working', target: 'execution' });
  });
  it.each(['stale', 'error', 'loading'])('never presents %s data as current success', (freshness) => {
    expect(context({ freshness })).toMatchObject({ status: 'unknown', target: 'refresh' });
  });
  it('rejects a foreign project projection', () => {
    expect(context({ projectKey: 'B' })).toMatchObject({ status: 'unknown', target: 'refresh' });
    expect(context({ projectAssistant: { ...projectAssistant, project_key: 'B' } }))
      .toMatchObject({ status: 'unknown', target: 'refresh' });
  });
  it('does not invent an available state for missing or unsupported projection', () => {
    expect(context({ workspace: null })).toMatchObject({ status: 'unknown', target: 'refresh' });
    expect(context({ workspace: { schema_version: 'future' } })).toMatchObject({ status: 'unknown' });
  });
  it('completed execution is not accepted delivery', () => {
    expect(context({ workspace: { ...workspace, mission: { ...workspace.mission, status: 'completed' } } }))
      .toMatchObject({ status: 'ended', reason: 'work.current.ended', target: 'outcomes' });
  });
  it('reads decisions, drafts and request recovery from the project assistant', () => {
    const assistant = { ...projectAssistant, pending_team_decision: { status: 'pending' },
      proposed_task: { status: 'pending' }, assistant_requests: { turn: { status: 'failed' } } };
    const show = () => context({ workspace: { ...workspace, mission: null }, projectAssistant: assistant });
    expect(show()).toMatchObject({ status: 'needs_input', target: 'team' });
    assistant.pending_team_decision = null;
    expect(show()).toMatchObject({ status: 'needs_input', target: 'draft' });
    assistant.proposed_task.status = 'cancelled';
    expect(show()).toMatchObject({ status: 'needs_input', target: 'recovery' });
    assistant.assistant_requests = {};
    expect(show()).toMatchObject({ status: 'idle', target: 'composer' });
  });
  it('a delayed focus cannot jump into a different project', () => {
    let callback;
    vi.stubGlobal('requestAnimationFrame', (fn) => { callback = fn; });
    const root = document.createElement('main');
    root.dataset.contextScope = 'A';
    root.innerHTML = '<section class="team-attention"></section>';
    document.body.append(root);
    const focus = vi.spyOn(root.firstChild, 'focus');
    focusWorkContext(root, 'attention');
    root.dataset.contextScope = 'B';
    callback();
    expect(focus).not.toHaveBeenCalled();
    root.remove();
    vi.unstubAllGlobals();
  });
});
