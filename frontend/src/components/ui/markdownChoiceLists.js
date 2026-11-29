// Manager replies use numbered questions with bullet options. Older replies
// also put both alternatives on the same line after a bold topic.
function readChoiceQuestion(item) {
  if (item.checked !== null) return null;
  let prompt;
  let options;
  if (item.children.length) {
    const [list] = item.children;
    const heading = item.content.match(/^\*\*([^*\n]+[?？])\*\*$/u);
    if (!heading || item.children.length !== 1 || list.type !== 'list' || list.ordered
      || list.items.some(option => option.checked !== null || option.children.length || option.content.includes('\n'))) return null;
    prompt = heading[1];
    options = list.items.map(option => option.content.trim());
  } else {
    const question = item.content.match(/^\*\*([^*\n]+?)\*\*\s*[:：]\s*(.+)[?？]$/u);
    if (!question) return null;
    prompt = question[1];
    options = question[2].split(/[,，]\s*(?:还是|或者)\s*|,?\s+or\s+/iu).map(option => option.trim());
    if (options.length !== 2) return null;
  }
  if (options.length < 2 || options.some(option => !option) || new Set(options).size !== options.length) return null;
  return { prompt, options };
}

export function groupMarkdownChoices(blocks) {
  const result = [];
  for (const block of blocks) {
    const questions = block.type === 'list' && block.ordered ? block.items.map(readChoiceQuestion) : [];
    if (!questions.length || !questions.every(Boolean)) {
      result.push(block);
      continue;
    }
    // Markdown can separate consecutive numbered questions with blank lines.
    const previous = result.at(-1);
    if (previous?.type === 'choices') previous.questions.push(...questions);
    else result.push({ type: 'choices', questions });
  }
  return result;
}
