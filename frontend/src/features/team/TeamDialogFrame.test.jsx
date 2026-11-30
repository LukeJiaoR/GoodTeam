import { fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import { expect, test, vi } from 'vitest';
import TeamDialogFrame from './TeamDialogFrame';

test('the shared frame preserves form focus, dismissal policy, and submission', () => {
  const submit = vi.fn((event) => event.preventDefault());
  function Fixture({ busy }) {
    const [open, setOpen] = useState(false);
    return <div>
      <div><button onClick={() => setOpen(true)}>Open configuration</button></div>
      {open && <TeamDialogFrame as="form" presentation="sheet" title="Edit configuration"
        closeLabel="Close" closeDisabled={busy} dismissLocked={busy}
        onClose={() => setOpen(false)} onSubmit={submit}>
        <button type="submit">Save</button>
      </TeamDialogFrame>}
    </div>;
  }
  const view = render(<Fixture busy={false} />);
  const trigger = screen.getByRole('button', { name: 'Open configuration' });
  trigger.focus();
  fireEvent.click(trigger);
  const dialog = screen.getByRole('dialog', { name: 'Edit configuration' });
  const close = within(dialog).getByRole('button', { name: 'Close' });
  expect(close).toHaveFocus();
  expect(dialog.parentElement).toHaveClass('team-dialog-backdrop--sheet');
  expect(trigger.parentElement).toHaveAttribute('inert');

  view.rerender(<Fixture busy />);
  expect(close).toBeDisabled();
  fireEvent.keyDown(dialog, { key: 'Escape' });
  fireEvent.mouseDown(dialog.parentElement);
  expect(dialog).toBeInTheDocument();

  view.rerender(<Fixture busy={false} />);
  fireEvent.submit(dialog);
  expect(submit).toHaveBeenCalledTimes(1);
  fireEvent.mouseDown(dialog);
  expect(dialog).toBeInTheDocument();
  fireEvent.keyDown(dialog, { key: 'Escape' });
  expect(dialog).not.toBeInTheDocument();
  expect(trigger).toHaveFocus();
  expect(trigger.parentElement).not.toHaveAttribute('inert');
});
