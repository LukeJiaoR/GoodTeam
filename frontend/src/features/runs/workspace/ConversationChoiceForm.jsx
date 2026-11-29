import { useRef, useState } from 'react';
import Button from '../../../components/ui/Button';

export default function ConversationChoiceForm({ questions, onReply, busy, language, t }) {
  const [status, setStatus] = useState('ready');
  const submitting = useRef(false);
  const locked = Boolean(busy) || status === 'sending' || status === 'sent';

  async function submit(event) {
    event.preventDefault();
    if (locked || submitting.current || !event.currentTarget.reportValidity()) return;
    const values = new FormData(event.currentTarget);
    const separator = language === 'zh-CN' ? '：' : ': ';
    const reply = questions.map(({ prompt }, index) => {
      const join = /[?？]$/u.test(prompt) ? ' ' : separator;
      return `${index + 1}. ${prompt}${join}${values.get(`choice-${index}`)}`;
    }).join('\n');
    submitting.current = true;
    setStatus('sending');
    try {
      setStatus(await onReply(reply) === false ? 'error' : 'sent');
    } catch {
      setStatus('error');
    } finally {
      submitting.current = false;
    }
  }

  return (
    <form className="conversation-choices" aria-label={t('assistant.choices.form')} onSubmit={submit}>
      {questions.map(({ prompt, options }, index) => (
        <fieldset key={index} disabled={locked}>
          <legend>{prompt}</legend>
          <div className="conversation-choices__options">
            {options.map(option => (
              <label key={option}>
                <input type="radio" name={`choice-${index}`} value={option} required />
                <span>{option}</span>
              </label>
            ))}
          </div>
        </fieldset>
      ))}
      {status === 'error' ? <span role="alert">{t('work.questions.sendUnconfirmed')}</span> : null}
      {status === 'sent' ? <span role="status">{t('assistant.choices.sent')}</span> : (
        <Button type="submit" busy={status === 'sending'} disabled={locked}>
          {t('assistant.choices.submit')}
        </Button>
      )}
    </form>
  );
}
