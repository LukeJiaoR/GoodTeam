import {
  ArrowUpRight, Blocks, Cable, ChartNoAxesColumn, Database, Globe2, Moon, Palette, SlidersHorizontal, Sun, Users,
} from 'lucide-react';
import { Link, useOutletContext, useParams, useSearchParams } from 'react-router-dom';
import PageHeading from '../../components/ui/PageHeading';
import Button from '../../components/ui/Button';
import { routes } from '../../lib/routing/routes';
import ProviderSettings from './ProviderSettings';
import './settingsCompact.css';

const sections = [
  ['general', SlidersHorizontal],
  ['providers', Cable],
  ['agents', Blocks],
  ['memory', Database],
  ['usage', ChartNoAxesColumn],
];

function GeneralSettings({ t, preferences }) {
  const { darkMode, setDarkMode, languagePreference, setLanguagePreference, motionPreference, setMotionPreference } = preferences;
  return (
    <div className="settings-compact__preferences">
      <section className="studio-settings-section studio-settings-section--row" aria-labelledby="settings-appearance">
        <header>
          <Palette size={19} aria-hidden="true" />
          <div>
            <h2 id="settings-appearance">{t('product.appearance.label')}</h2>
            <p>{t('product.studio.appearanceHint')}</p>
          </div>
        </header>
        <div className="settings-compact__theme" role="group" aria-labelledby="settings-appearance">
          {[[false, Sun, 'light'], [true, Moon, 'dark']].map(([dark, Icon, key]) => (
            <Button variant="secondary" key={key} className="settings-compact__theme-option"
              aria-pressed={darkMode === dark} onClick={() => setDarkMode(dark)}>
              <Icon size={14} aria-hidden="true" />{t('product.appearance.' + key)}
            </Button>
          ))}
        </div>
      </section>
      <section className="studio-settings-section studio-settings-section--row" aria-labelledby="settings-language">
        <header>
          <Globe2 size={19} aria-hidden="true" />
          <div>
            <h2 id="settings-language">{t('product.language.label')}</h2>
            <p>{t('product.studio.languageHint')}</p>
          </div>
        </header>
        <select aria-labelledby="settings-language" value={languagePreference} onChange={e => setLanguagePreference(e.target.value)}>
          {[['auto', 'auto'], ['en', 'en'], ['zh-CN', 'zhCN']].map(([value, key]) =>
            <option value={value} key={value}>{t('product.language.' + key)}</option>)}
        </select>
      </section>
      <section className="studio-settings-section studio-settings-section--row" aria-labelledby="settings-motion">
        <header>
          <Palette size={19} aria-hidden="true" />
          <div>
            <h2 id="settings-motion">{t('product.motion.label')}</h2>
            <p id="settings-motion-hint">{t('product.motion.hint')}</p>
          </div>
        </header>
        <select aria-labelledby="settings-motion" aria-describedby="settings-motion-hint"
          value={motionPreference} onChange={e => setMotionPreference(e.target.value)}>
          {['system', 'reduce'].map(value => <option value={value} key={value}>{t('product.motion.' + value)}</option>)}
        </select>
      </section>
    </div>
  );
}

export default function SettingsPage() {
  const { projectKey = '' } = useParams();
  const [params] = useSearchParams();
  const selected = params.get('section');
  const section = sections.some(([id]) => id === selected) ? selected : 'general';
  const { t, preferences } = useOutletContext();

  return (
    <main id="main-content" className="studio-settings-page settings-compact">
      <PageHeading compact eyebrow={projectKey || undefined} title={t('product.studio.settings')} />
      <div className="settings-layout">
        <nav className="settings-sections" aria-label={t('settings.sections')}>
          {sections.map(([id, Icon]) => {
            const next = new URLSearchParams(params);
            if (id === 'general') next.delete('section');
            else next.set('section', id);
            return (
              <Link key={id} to={{ search: next.toString() }} aria-current={section === id ? 'page' : undefined}>
                <Icon size={16} aria-hidden="true" />{t('settings.' + id)}
              </Link>
            );
          })}
        </nav>
        <div className="settings-panel">
          {section === 'general'
            ? <GeneralSettings t={t} preferences={preferences} />
            : <ProviderSettings key={section} t={t} section={section} />}
          {section === 'agents' && projectKey && (
            <section className="studio-settings-section studio-settings-section--row">
              <header>
                <Users size={19} aria-hidden="true" />
                <div>
                  <h2>{t('product.studio.runtimeTitle')}</h2>
                  <p>{t('product.studio.runtimeHint')}</p>
                </div>
              </header>
              <Link className="product-button product-button--secondary" to={routes.projectTeam(projectKey)}>
                {t('product.studio.configureTeam')}<ArrowUpRight size={15} aria-hidden="true" />
              </Link>
            </section>
          )}
        </div>
      </div>
    </main>
  );
}
