/**
 * [INPUT]: Team 对话框标题、关闭策略和内容。
 * [OUTPUT]: 共享的无障碍对话框、标题、焦点边界与底部操作。
 * [POS]: 只处理呈现与关闭动作，不参与提交。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import { X } from 'lucide-react';
import { useId, useRef } from 'react';
import Button from '../../components/ui/Button';
import useTeamDialog from './useTeamDialog';

export default function TeamDialogFrame({
  as: Frame = 'section', className = 'team-dialog', presentation,
  title, eyebrow, description, closeLabel, closeDisabled, dismissLocked = false,
  onClose, onSubmit, children,
}) {
  const titleId = useId();
  const dialogRef = useRef(null);
  const closeRef = useRef(null);
  const dismiss = () => { if (!dismissLocked) onClose(); };
  const handleKeyDown = useTeamDialog(dialogRef, closeRef, dismiss);
  return (
    <div className={`team-dialog-backdrop${presentation === 'sheet' ? ' team-dialog-backdrop--sheet' : ''}`}
      onMouseDown={(event) => { if (event.target === event.currentTarget) dismiss(); }}>
      <Frame ref={dialogRef} className={className} role="dialog" tabIndex={-1} aria-modal="true" aria-labelledby={titleId}
        onKeyDown={handleKeyDown} onSubmit={onSubmit}>
        <header className="team-dialog__header">
          <div>
            {eyebrow != null ? <p className="team-dialog__eyebrow">{eyebrow}</p> : null}
            <h2 id={titleId}>{title}</h2>
            {description != null ? <p>{description}</p> : null}
          </div>
          <button ref={closeRef} className="team-icon-button" type="button"
            disabled={closeDisabled} onClick={onClose} aria-label={closeLabel}>
            <X aria-hidden="true" size={18} />
          </button>
        </header>
        {children}
      </Frame>
    </div>
  );
}

export function TeamDialogActions({ onClose, closeLabel, closeDisabled, submit, children }) {
  return (
    <footer className="team-dialog__footer">
      {children}
      <Button variant="secondary" disabled={closeDisabled} onClick={onClose}>{closeLabel}</Button>
      {submit ? <Button type="submit" busy={submit.busy} disabled={submit.disabled}>{submit.label}</Button> : null}
    </footer>
  );
}
