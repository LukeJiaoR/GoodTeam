import { act, renderHook, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import useSkillLibrary from './useSkillLibrary';

it('keeps prior reads visible but only marks the latest request ready across retries and source changes', async () => {
  const skills = [{ skill_id: 'local' }];
  let finishLate;
  const oldApi = { getSkillLibrary: vi.fn()
    .mockResolvedValueOnce({ skills })
    .mockImplementationOnce(() => { throw new Error('unavailable'); })
    .mockImplementationOnce(() => new Promise((resolve) => { finishLate = resolve; })) };
  const nextApi = { getSkillLibrary: vi.fn().mockResolvedValue({ skills: [] }) };
  const { result, rerender } = renderHook(useSkillLibrary, { initialProps: oldApi });
  await waitFor(() => expect(result.current.ready).toBe(true));

  act(result.current.reload);
  await waitFor(() => expect(result.current.error?.message).toBe('unavailable'));
  expect(result.current).toMatchObject({ ready: false, hasSnapshot: true, skills });
  act(result.current.reload);
  expect(result.current.loading).toBe(true);
  rerender(nextApi);
  await waitFor(() => expect(result.current.ready).toBe(true));
  await act(async () => finishLate({ skills }));
  expect(result.current.skills).toEqual([]);
  expect(oldApi.getSkillLibrary.mock.lastCall[0].signal.aborted).toBe(true);

  let finishReturn;
  oldApi.getSkillLibrary.mockResolvedValueOnce({ skills });
  nextApi.getSkillLibrary.mockImplementationOnce(() => new Promise((resolve) => { finishReturn = resolve; }));
  rerender(oldApi);
  rerender(nextApi);
  expect(result.current).toMatchObject({ loading: true, ready: false, hasSnapshot: true });
  await act(async () => finishReturn({ skills }));
  expect(result.current).toMatchObject({ ready: true, skills });
});
