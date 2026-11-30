import MarkdownView from '../../components/ui/MarkdownView';
import FileLocation from '../../components/ui/FileLocation';
import { fileName, isAbsoluteFilePath } from '../../lib/presentation/filePresentation';
import { translate } from '../../i18n';

const OVERVIEW_FIELDS = [
  ['stack', 'technology_stack', 'tech_stack', 'stack'],
  ['structure', 'directory_structure', 'directories', 'structure', 'tree'],
  ['entryPoints', 'entry_points', 'entrypoints', 'entries'],
  ['documents', 'key_documents', 'documents', 'docs'],
  ['constraints', 'constraints', 'project_constraints'],
  ['risks', 'risks', 'potential_risks'],
  ['nextSteps', 'next_steps', 'recommendations'],
];
const COMMAND_GROUPS = ['run', 'test', 'lint', 'format', 'build', 'check'];
const WRAPPERS = ['artifact', 'overview', 'data', 'content'];

function unwrapArtifact(value) {
  // A historical response can wrap a JSON string or contain a Markdown summary.
  const seen = new Set();
  while (value) {
    if (typeof value === 'string') {
      try { value = JSON.parse(value); } catch { return { raw_summary: value }; }
      continue;
    }
    if (typeof value !== 'object' || Array.isArray(value) || seen.has(value)) return null;
    seen.add(value);
    const key = WRAPPERS.find(name => value[name]);
    if (!key) return value;
    value = value[key];
  }
  return null;
}

function asItems(value) {
  if (value === undefined || value === null || value === '') return [];
  if (Array.isArray(value)) return value;
  if (typeof value === 'object') {
    return Object.entries(value).map(([key, item]) => (
      item && typeof item === 'object' && !Array.isArray(item)
        ? { label: key, ...item }
        : { label: key, value: item }
    ));
  }
  return [value];
}

function itemText(item) {
  if (typeof item === 'string' || typeof item === 'number') return String(item);
  if (!item || typeof item !== 'object') return '';
  return String(
    item.name
    || item.path
    || item.label
    || item.title
    || item.description
    || item.value
    || '',
  );
}

function commandGroups(commands) {
  const groups = new Map();
  function add(kind, command) {
    const text = typeof command === 'string' ? command : String(command?.command || command?.value || command?.name || '');
    if (!text) return;
    const group = COMMAND_GROUPS.includes(kind) ? kind : 'other';
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push(text);
  }
  if (Array.isArray(commands)) {
    for (const command of commands) add(String(command?.kind || '').toLowerCase(), command);
  } else if (commands && typeof commands === 'object') {
    const kinds = [...COMMAND_GROUPS, ...Object.keys(commands).filter(kind => !COMMAND_GROUPS.includes(kind))];
    for (const kind of kinds) {
      for (const command of asItems(commands[kind])) add(kind, command);
    }
  } else {
    add('other', commands);
  }
  return [...groups];
}

export default function RepositoryOverview({ artifact, language = 'en' }) {
  const t = (key, params) => translate(language, key, params);
  const overview = unwrapArtifact(artifact);
  if (!overview) return null;

  const fields = OVERVIEW_FIELDS
    .map(([label, ...names]) => ({
      label, items: asItems(names.map(name => overview[name]).find(value => value != null)),
    }))
    .filter(({ items }) => items.length > 0);
  const commands = commandGroups(overview.commands ?? overview.discovered_commands);

  return (
    <section className="repository-overview" aria-labelledby="repository-overview-title">
      <div className="projects-section-heading">
        <h2 id="repository-overview-title">{t('readiness.overview.title')}</h2>
        <p>{t('readiness.overview.description')}</p>
      </div>

      {overview.raw_summary ? (
        <div className="repository-overview-raw-wrap">
          <MarkdownView content={overview.raw_summary} />
        </div>
      ) : null}

      <div className="repository-overview-grid">
        {fields.map(({ label, items }) => (
          <section className="repository-overview-group" key={label}>
            <h3>{t(`readiness.overview.${label}`)}</h3>
            <ul>
              {items.map((item, index) => {
                const text = itemText(item);
                const path = typeof item === 'object' ? item?.path : text;
                if (isAbsoluteFilePath(path)) {
                  return <li key={`${path}-${index}`}><FileLocation path={path} label={item?.name || item?.title || fileName(path)} t={t} /></li>;
                }
                return text ? <li key={`${text}-${index}`}>{text}</li> : null;
              })}
            </ul>
          </section>
        ))}

        {commands.length > 0 ? (
          <section className="repository-overview-group repository-overview-commands">
            <h3>{t('readiness.overview.commands')}</h3>
            {commands.map(([kind, values]) => (
              <div className="repository-command-group" key={kind}>
                <h4>{t(`readiness.overview.command.${kind}`)}</h4>
                <ul>
                  {values.map((value, index) => <li key={`${value}-${index}`}><code>{value}</code></li>)}
                </ul>
              </div>
            ))}
          </section>
        ) : null}
      </div>
    </section>
  );
}
