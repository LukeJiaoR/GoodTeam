import { useEffect } from 'react';
import { handleDialogKeyDown } from '../../utils/dialogKeyboard';

export default function useTeamDialog(dialogRef, closeRef, onClose) {
  useEffect(() => {
    const trigger = document.activeElement;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const background = [];
    let ancestor = dialogRef.current?.parentElement;
    while (ancestor && ancestor !== document.body) {
      for (const sibling of ancestor.parentElement?.children || []) {
        if (sibling !== ancestor) {
          background.push([sibling, sibling.hasAttribute('inert')]);
          sibling.setAttribute('inert', '');
        }
      }
      ancestor = ancestor.parentElement;
    }
    closeRef.current?.focus();
    return () => {
      document.body.style.overflow = overflow;
      for (const [element, inert] of background) element.toggleAttribute('inert', inert);
      if (trigger?.isConnected) trigger.focus();
    };
  }, [closeRef, dialogRef]);

  return (event) => handleDialogKeyDown(event, onClose);
}
