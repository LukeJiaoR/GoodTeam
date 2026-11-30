// Handle keys inside the dialog that received the event, including the case
// where its last enabled control disappears while a request is pending.
export function handleDialogKeyDown(event, onClose) {
  if (event.defaultPrevented) return;
  if (event.key === 'Escape' && onClose) {
    event.preventDefault();
    onClose();
    return;
  }
  if (event.key !== 'Tab') return;
  const dialog = event.currentTarget;
  const controls = [...dialog.querySelectorAll('button, input, select, textarea, summary, [href], [tabindex]')]
    .filter(element => {
      if (element.matches(':disabled, input[type="hidden"]') || element.closest('[hidden], .hidden, [inert]')) return false;
      if (element.hasAttribute('tabindex') && element.tabIndex < 0) return false;
      const collapsed = element.closest('details:not([open])');
      return !collapsed || element === collapsed.querySelector('summary');
    });
  const first = controls[0];
  const last = controls.at(-1);
  const boundary = event.shiftKey ? first : last;
  if (!first || document.activeElement === boundary) {
    event.preventDefault();
    (first ? (event.shiftKey ? last : first) : dialog).focus();
  }
}
