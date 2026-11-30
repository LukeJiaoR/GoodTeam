const RECOVERY_PRESENTATIONS = Object.freeze({
  choose_another_directory: 'choose',
  retry: 'retry',
  retry_request: 'retry',
  retry_from_goodteam_origin: 'reload_page',
  reload_project: 'retry',
  return_to_projects: 'return',
  fix_permissions: 'guidance',
  report_request_id: 'guidance',
  edit_project_settings: 'ignore',
  choose_project_mode: 'ignore',
  choose_project: 'ignore',
});

export function projectErrorMessage(code, t) {
  const key = `projects.errors.${code}`;
  const message = t(key);
  return message === key ? t('product.errors.generic') : message;
}

export function projectRecoveryPresentation(recovery) {
  return RECOVERY_PRESENTATIONS[recovery] || 'ignore';
}
