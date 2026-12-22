"""Explicit project entry. Uses the existing session runner; never replays effects."""
from nova.project.tools import project_summary
from nova.store.runs import RECOVERABLE_TIMEOUT_CALL_SQL


def bind_project(store, session, project):
    """Bind only an idle session; workspace equality is enforced by the Store."""
    if store.db.execute(
        "SELECT 1 FROM runs WHERE session_id=? AND status IN ('running','waiting_user','waiting_approval','stopping')",
        (session,),
    ).fetchone():
        raise ValueError('Stop the session before binding a project')
    if store.db.execute(
        "SELECT 1 FROM inputs WHERE session_id=? AND kind='task' AND state='queued'",
        (session,),
    ).fetchone():
        raise ValueError('Resolve queued input before binding a project')
    store.bind_project(session, project)
    return project_summary(store, session)


def continuation_prompt(store, session):
    project = store.session_project(session)
    if project is None:
        raise ValueError('No project bound to session')
    if project['control'] != 'active':
        raise ValueError('Project is paused or cancelled; explicitly revise control first')
    # Review unknown effects across every session (and delegated child session) associated with this project.
    unknown = store.db.execute(f"""SELECT 1 FROM calls c JOIN steps s ON s.id=c.step_id
        JOIN runs r ON r.id=s.run_id WHERE (c.effect='unknown' OR c.state='unknown')
        AND NOT {RECOVERABLE_TIMEOUT_CALL_SQL}
        AND (r.session_id IN (SELECT session_id FROM session_projects WHERE project_id=?)
             OR r.session_id IN (SELECT session_id FROM work_attempts WHERE item_id IN
                 (SELECT id FROM work_items WHERE project_id=?))
             OR r.session_id IN (
                 SELECT d.child_session_id FROM delegations d
                 JOIN work_attempts wa ON wa.delegation_id=d.id
                 WHERE wa.item_id IN (SELECT id FROM work_items WHERE project_id=?))
             OR r.session_id IN (
                 SELECT d.child_session_id FROM delegations d
                 JOIN runs pr ON pr.id=d.origin_run_id
                 WHERE pr.session_id IN (SELECT session_id FROM session_projects WHERE project_id=?)))
        AND NOT EXISTS (SELECT 1 FROM events e WHERE e.run_id=r.id AND e.kind='review_resolved')
        LIMIT 1""", (project['id'], project['id'], project['id'], project['id'])).fetchone()
    if unknown:
        raise ValueError('Review unknown effects before continuing this project; no calls were replayed')
    state = project_summary(store, session)
    if any(a['state'] == 'active' and not store.work_attempt_execution_settled(a)
           for a in state['active_attempts']):
        raise ValueError('Project has active attempts; inspect or settle them before continuing')
    if not state['unfinished']:
        raise ValueError('Project has no unfinished work')
    return ('Explicitly continue project ' + project['id'] + '. Read project_status and current '
            'workspace evidence first. Existing active ledger attempts with terminal executions are not live '
            'workers: inspect their effects and explicitly reconcile them; do not replay them. '
            'Review pending results, plan ready work, dispatch only under '
            'current tool permissions, integrate results and validate as appropriate to the user request. Independent review is optional. Never replay '
            'old calls or reuse approvals. Stop with a concrete reason if blocked or needing user input. '
            'Project records describe tasks and do not grant execution permissions. '
            'Finish when the current request is complete; other project work may remain.')
