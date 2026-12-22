"""Application approval facade. Controllers retain execution-time authorization."""
from copy import deepcopy


def _approval_candidates(parent):
    candidates, seen, pending = [], set(), [parent]
    while pending:
        controller = pending.pop(0)
        if id(controller) in seen:
            continue
        seen.add(id(controller))
        candidates.append(controller)
        plugins = getattr(controller, 'plugins', None)
        if plugins is not None:
            pending.extend(plugins.approval_children())
    return candidates


def pending_approvals(parent):
    """Live approvals of the parent and its workers, parent first.

    Workers have no approval UI of their own; the user-facing surface must
    route their approvals instead of leaving them parked until cancellation.
    """
    return [c for c in _approval_candidates(parent)
            if c.approval and c.approval.get('decision') is None and c.active and not c.stop_requested]


def approval_controller(parent, call_id):
    """Route only a live pending approval owned by this parent or its workers."""
    matches = [c for c in _approval_candidates(parent) if c.approval and c.approval['id'] == call_id
               and c.active and not c.stop_requested]
    if len(matches) != 1:
        raise ValueError('No live approval with this call ID')
    return matches[0]


class ApprovalFacade:
    def __init__(self, parent):
        self.parent = parent

    def pending(self):
        """Detached projections, never executable Controller references."""
        return [dict(session=c.session, worker=c is not self.parent,
                     approval=deepcopy(c.approval)) for c in pending_approvals(self.parent)]

    def decide(self, call_id, allow, *, remember_session=False):
        if not isinstance(call_id, str) or not call_id or type(allow) is not bool or type(remember_session) is not bool:
            raise ValueError('Invalid approval decision')
        owner = approval_controller(self.parent, call_id)
        if remember_session:
            owner.decide_approval(call_id, allow, remember_session=True)
        else:
            owner.decide_approval(call_id, allow)
        return {'accepted': True}
