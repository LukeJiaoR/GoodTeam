import { ChevronRight } from 'lucide-react';
import { Link } from 'react-router-dom';
import ProductError from '../../components/ui/ProductError';
import { routes } from '../../lib/routing/routes';
import { projectApi } from '../projects/projectApi';
import useProjectsSnapshot from '../projects/useProjectsSnapshot';
import TeamPage from '../team/TeamPage';

function TeamProjectPicker({ t }) {
  const { projects, status, error, refresh } = useProjectsSnapshot(projectApi);
  return (
    <section className="studio-settings-section" aria-labelledby="settings-team-title">
      <header>
        <div>
          <h2 id="settings-team-title">{t('settings.team')}</h2>
          <p>{t('settings.chooseTeamProject')}</p>
        </div>
      </header>
      {status === 'loading' && <p role="status">{t('product.states.loading')}</p>}
      {error && <ProductError error={error} onRetry={refresh} t={t} />}
      {status === 'ready' && !projects.length && (
        <Link className="settings-text-link" to={routes.projects()}>{t('projects.launcher.emptyTitle')}</Link>
      )}
      {projects.length > 0 && (
        <ul className="settings-team-projects">
          {projects.map(({ project }) => (
            <li key={project.project_key}>
              <Link to={{ pathname: routes.projectSettings(project.project_key), search: '?section=team' }}>
                <span>{project.display_name}</span>
                {project.display_name !== project.project_key && <small>{project.project_key}</small>}
                <ChevronRight size={16} aria-hidden="true" />
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default function TeamSettings({ projectKey, t }) {
  if (!projectKey) return <TeamProjectPicker t={t} />;
  return (
    <section className="settings-team" aria-label={t('settings.team')}>
      <TeamPage inSettings />
    </section>
  );
}
