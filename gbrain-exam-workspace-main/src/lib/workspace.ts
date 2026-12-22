export function workspaceDestination(workspace: 'admin' | 'employee', from: unknown): string {
  const route = typeof from === 'string' ? from : '';
  const allowed = workspace === 'admin' ? /^\/(dashboard|templates|exams|results|organization|settings)(?:\/|[?#]|$)/ : /^\/(my-exams|my-analysis|attempts)(?:\/|[?#]|$)/;
  return allowed.test(route) ? route : workspace === 'admin' ? '/dashboard' : '/my-exams';
}
