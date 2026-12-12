/**
 * [INPUT]: 读取产品路由、项目目录、导航目标与外观偏好。
 * [OUTPUT]: 提供共享顶栏、侧栏与页面 Outlet 上下文，包括当前项目显示名。
 * [POS]: 在产品路由外层协调项目与任务导航的展开和焦点。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import { ChevronRight, PanelLeftClose, PanelLeftOpen } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import ProjectSidebar from './ProjectSidebar';
import { projectApi } from '../features/projects/projectApi';
import useProjectsSnapshot from '../features/projects/useProjectsSnapshot';
import { ManagerProfileContext, useManagerProfileState } from '../features/workspace/managerProfile';
import { Outlet, useLocation } from 'react-router-dom';
import { useAppearancePreferences } from '../hooks/useAppearancePreferences';
import { projectNavigationDestinations, rememberProjectLocation } from '../lib/routing/projectNavigation';
import { routes } from '../lib/routing/routes';

const PROJECT_PAGE_LABELS = {
  work: 'product.workNavigation.workbench',
  team: 'product.workNavigation.team',
  knowledge: 'product.workNavigation.knowledge',
  settings: 'product.studio.settings',
};
const NARROW_SIDEBAR = '(max-width: 767px)';
const isNarrowSidebar = () => globalThis.matchMedia?.(NARROW_SIDEBAR).matches ?? false;

export default function ProductLayout() {
  const { pathname, search } = useLocation();
  const preferences = useAppearancePreferences();
  const { language, t } = preferences;
  const projectsSnapshot = useProjectsSnapshot(projectApi);
  const [projectNavigationHost, setProjectNavigationHost] = useState(null);
  const [workQuery, setWorkQuery] = useState('');
  const [narrowSidebar, setNarrowSidebar] = useState(isNarrowSidebar);
  const [sidebarExpanded, setSidebarExpanded] = useState(() => !isNarrowSidebar());
  const sidebarToggleRef = useRef(null);
  useEffect(() => {
    const query = globalThis.matchMedia?.(NARROW_SIDEBAR);
    const syncSidebar = event => {
      setNarrowSidebar(event.matches);
      if (event.matches) setSidebarExpanded(false);
    };
    query?.addEventListener?.('change', syncSidebar);
    return () => query?.removeEventListener?.('change', syncSidebar);
  }, []);
  const projectMatch = pathname.match(/^\/projects\/([^/]+)\/(?:home|team|work|knowledge|settings)(?:\/|$)/);
  const projectKey = (() => {
    try { return projectMatch ? decodeURIComponent(projectMatch[1]) : ''; } catch { return ''; }
  })();
  const projectName = projectsSnapshot.projects.find(item => item.project.project_key === projectKey)?.project.display_name || projectKey;
  const destinations = projectNavigationDestinations(projectKey, pathname, search);
  const settingsDestination = projectKey ? routes.projectSettings(projectKey) : '/settings';
  useEffect(() => { rememberProjectLocation(pathname, search); }, [pathname, search]);
  const isProjectsRoute = pathname === '/projects';
  const isWorkspaceRoute = pathname === '/';
  const currentSection = pathname.match(/^\/projects\/[^/]+\/(work|team|knowledge|settings)(?:\/|$)/)?.[1];
  const isWorkRoute = Boolean(projectKey);
  const sectionTitle = t(isWorkspaceRoute ? 'product.studio.chat' : (PROJECT_PAGE_LABELS[pathname === '/settings' ? 'settings' : currentSection] || 'product.studio.projects'));
  const workRoute = currentSection === 'work';
  const managerProfile = useManagerProfileState(isWorkspaceRoute || workRoute);
  const sidebarLabel = t(sidebarExpanded ? 'work.navigation.collapse' : 'work.navigation.expand');
  const closeProjectNavigation = () => {
    if (!narrowSidebar || !sidebarExpanded) return;
    if (document.activeElement?.closest('#studio-sidebar')) sidebarToggleRef.current?.focus();
    setSidebarExpanded(false);
  };
  const handleSidebarEscape = event => {
    if (event.key !== 'Escape' || event.defaultPrevented || !sidebarExpanded) return;
    event.preventDefault();
    setSidebarExpanded(false);
    sidebarToggleRef.current?.focus();
  };
  const sidebarToggle = (
    <button type="button" ref={sidebarToggleRef} className="studio-sidebar-toggle"
      aria-label={sidebarLabel} title={sidebarLabel} aria-expanded={sidebarExpanded} aria-controls="studio-sidebar-content"
      onClick={() => setSidebarExpanded(!sidebarExpanded)} onKeyDown={handleSidebarEscape}>
      {sidebarExpanded ? <PanelLeftClose size={18} aria-hidden="true" /> : <PanelLeftOpen size={18} aria-hidden="true" />}
    </button>
  );
  const openProjectNavigation = () => {
    setSidebarExpanded(true);
    const group = projectNavigationHost?.closest('details');
    if (group) group.open = true;
    requestAnimationFrame(() => {
      const nav = projectNavigationHost?.querySelector('#project-task-navigation');
      nav?.scrollIntoView?.({ block: 'nearest' });
      nav?.focus();
    });
  };
  return (
    <div data-sidebar={sidebarExpanded ? 'expanded' : 'collapsed'} className={`product-shell product-shell--workspace product-shell--studio${isWorkRoute ? ' product-shell--work' : ''}${isProjectsRoute ? ' product-shell--projects' : ''}`}>
      <a className="product-skip-link" href="#main-content">{t('product.navigation.skipToContent')}</a>
      <header className="studio-topbar">
        {narrowSidebar ? sidebarToggle : null}
        <span className="studio-topbar__context" title={projectKey || undefined}>{projectKey || t('product.studio.workspace')}</span>
        <ChevronRight size={13} aria-hidden="true" />
        <strong>{sectionTitle}</strong>
      </header>
      <ProjectSidebar projectKey={projectKey} workRoute={workRoute} destinations={destinations} settingsDestination={settingsDestination}
        projectsSnapshot={projectsSnapshot}
        preferences={preferences} navigationHost={projectNavigationHost} setNavigationHost={setProjectNavigationHost}
        query={workQuery} setQuery={setWorkQuery} toggle={narrowSidebar ? null : sidebarToggle}
        onNavigate={closeProjectNavigation} onEscape={handleSidebarEscape} />
      <div className="studio-main">
        <ManagerProfileContext.Provider value={managerProfile}>
          <Outlet context={{ language, t, preferences, projectName, projectNavigationHost, workQuery, openProjectNavigation, closeProjectNavigation }} />
        </ManagerProfileContext.Provider>
      </div>
    </div>
  );
}
