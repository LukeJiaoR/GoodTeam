"""Persisted assignment -> runtime track -> job evidence, without a live provider."""
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from goodteam_os.assistant_requests import update_request
from goodteam_os.dispatch import _create_track_job
from goodteam_os.manager_execution import _parse_chat_turn, ManagerExecutionError
from goodteam_os.manager_tools import ManagerTools
from goodteam_os.project_iteration_execution import _runtime_tracks
from goodteam_os.task_assistant import TaskAssistantService
from goodteam_os.task_assistant_session import TaskAssistantSessionStore
from goodteam_os.tasks import LocalTaskStore, project_task_intent
from goodteam_os.workers import WorkerJobStore


@pytest.mark.parametrize("native", [False, True])
def test_delegated_contract_reaches_persisted_job_and_retains_source(tmp_path, monkeypatch, native):
    root = tmp_path / 'source'
    root.mkdir()
    config = tmp_path / 'projects/demo.local.yaml'
    config.parent.mkdir()
    config.write_text(f'key: DEMO\nrepos:\n  root: {root}\nworker_backend:\n  mode: fake\n')
    action = {'kind': 'queue_task', 'role': 'research', 'execution_policy': 'read_only',
              'write_domains': [], 'acceptance_criteria': ['Identify the provider and cite its config.'],
              'delegation': {'purpose': 'Identify the configured provider.',
                             'context': 'Prior discussion: compare current setup; unknown deployment.',
                             'scope': 'Read config only, no deployment or paid calls.'}}
    turn = {'intent': 'work_request', 'response': 'Queued research.',
            'task_intake': {'ready': True, 'missing_decisions': [], 'source_message_ids': ['request', 'answer']},
            'task_action': action}
    reply = {"intent": "project_question", "response": "Which provider should I check?"}
    def manager_turn(**_):
        return _parse_chat_turn(json.dumps(reply))

    service = TaskAssistantService(tmp_path, project_config=config, manager_turn=manager_turn)
    monkeypatch.setattr(service, '_readiness_state', lambda *_: {'project_mode': 'existing_project', 'lifecycle': 'ready'})
    monkeypatch.setattr(service, 'session', lambda *_, **kwargs: TaskAssistantSessionStore(tmp_path, 'DEMO').read())
    store = TaskAssistantSessionStore(tmp_path, 'DEMO')
    def bind(operation_id, source_id, content):
        store.bind_workspace_sources({
            "scope": "workspace", "status": "pending", "workspace_session_id": "workspace-conversation",
            "operation_id": operation_id, "source_message_ids": [source_id],
            "source_messages": [{"message_id": source_id, "content": content, "sequence": 1,
                                 "created_at": "2026-12-02T00:00:00Z", "attachments": []}],
        })

    bind("workspace-entry", "original", "Compare the configured providers.")
    request = dict(project_key='DEMO', root=root, text='开始', message_id='request')
    service.send_message(**request)
    answer = {**request, "text": "Check the local provider.", "message_id": "answer"}
    expected_sources = [request, answer]
    if native:
        bind("workspace-second", "additional", "Check the fallback provider too.")
        second = {**request, "text": "Start", "message_id": "second"}
        service.send_message(**second)
        repeat = {**request, "text": "Continue the first handoff.", "message_id": "repeat"}
        service.send_message(**repeat)
        initial_reference = store.read()["assistant_requests"]["request"]["workspace_reference"]
        update_request(store, "repeat", workspace_reference=initial_reference)
        bind("workspace-unselected", "unselected", "X" * 32_000)
        unrelated = {**request, "text": "Begin", "message_id": "unrelated"}
        service.send_message(**unrelated)
        service.send_message(**answer)
        runtime = SimpleNamespace(store=store, workspace=tmp_path, root=root, config=config)
        tool = ManagerTools(runtime, logical_id="answer", background=False)
        expected_sources = [second, request, repeat, answer]
        arguments = {**{key: value for key, value in action.items() if key != "kind"},
                     "source_message_ids": [item["message_id"] for item in expected_sources]}
        with pytest.raises(ValueError, match="Select fewer handoffs"):
            tool._queue_assignment({**arguments, "source_message_ids": [*arguments["source_message_ids"], "unrelated"]},
                                   "fixture-tool-too-large", ["answer"])
        assert not LocalTaskStore(root, "DEMO").list_tasks()
        proposal = tool._queue_assignment(arguments, "fixture-tool-1", ["answer"])
        # Selecting only the answer must not pull an unrelated handoff into this assignment.
        without_handoff = tool._queue_assignment({**arguments, "source_message_ids": ["answer"]},
                                                 "fixture-tool-2", ["answer"])
        answer_delegation = LocalTaskStore(root, "DEMO").get_task(without_handoff["project_task_id"])["delegation"]
        assert not {"workspace_reference", "workspace_references"}.intersection(answer_delegation)
        session = store.read()
    else:
        service.manager_turn = lambda **_: _parse_chat_turn(json.dumps(turn))
        session = service.send_message(**answer)['session']
    proposal = session['queued_task_proposals'][0]
    task = LocalTaskStore(root, 'DEMO').get_task(proposal['project_task_id'])
    assert proposal['exact_request'] == task['description'] == "\n\n".join(item["text"] for item in expected_sources)
    assert task['delegation']['source_messages'] == [
        {'message_id': item['message_id'], 'content': item['text']} for item in expected_sources
    ]
    assert project_task_intent(task)['delegation'] == task['delegation']
    first_reference = {
        'workspace_session_id': 'workspace-conversation', 'operation_id': 'workspace-entry',
        'messages': [{'message_id': 'original', 'content': 'Compare the configured providers.'}],
    }
    if native:
        assert task['delegation']['workspace_references'] == [first_reference, {
            'workspace_session_id': 'workspace-conversation', 'operation_id': 'workspace-second',
            'messages': [{'message_id': 'additional', 'content': 'Check the fallback provider too.'}],
        }]
    else:
        assert task['delegation']['workspace_reference'] == first_reference
    assert proposal['assignment']['delegation'] == action['delegation']
    track = _runtime_tracks(tmp_path, config, 'DEMO', root, [task], [proposal])[0]
    assert "already recorded the approval" in track["context"]
    assert track['role'] == 'research' and track['execution_policy'] == 'read_only'
    for part in [request['text'], *action['delegation'].values(), *action['acceptance_criteria']]:
        assert part in track['task']
    assert "[original] Compare the configured providers." in track["task"]
    if native:
        assert track["task"].count("[original]") == 1
        assert track["task"].index("handoff workspace-entry") < track["task"].index("handoff workspace-second")
        assert "[additional] Check the fallback provider too." in track["task"]
        assert "workspace-unselected" not in track["task"]
    jobs = WorkerJobStore(root)
    job = _create_track_job(jobs, run_id='contract', track=track, constraints=[], project_key='DEMO', command_key='contract-1')
    assert job['role'] == 'research' and job['project_task_id'] == task['id']
    assert (jobs.root / job['id'] / 'task.md').read_text() == track['task']
    assert len(service.send_message(**answer)['session']['queued_task_proposals']) == (2 if native else 1)
    corrupted = deepcopy(turn)
    corrupted['task_action']['delegation']['unknown_authority'] = 'publish'
    with pytest.raises(ManagerExecutionError, match='delegation'):
        _parse_chat_turn(json.dumps(corrupted))

    legacy = deepcopy(turn)
    del legacy['task_action']['delegation']
    with pytest.raises(ManagerExecutionError, match='task action'):
        _parse_chat_turn(json.dumps(legacy))
    assert _parse_chat_turn(json.dumps(legacy), require_delegation=False)['task_action'] == legacy['task_action']
