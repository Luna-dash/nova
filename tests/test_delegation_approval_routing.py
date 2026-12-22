import unittest
from types import SimpleNamespace

from nova.approvals import ApprovalFacade, approval_controller, pending_approvals
from unittest.mock import Mock


def ctl(session, approval=None, active='r', stopped=False):
    return SimpleNamespace(session=session, approval=approval, active=active, stop_requested=stopped, plugins=SimpleNamespace(approval_children=lambda: ()))


class Done:
    def __init__(self, done):
        self._d = done

    def done(self):
        return self._d


class PendingApprovalRoutingTests(unittest.TestCase):
    def tree(self, worker_approval, worker_done=False, parent_approval=None):
        worker = ctl('child', worker_approval)
        host = SimpleNamespace(controllers={'d1': worker}, tasks={'d1': Done(worker_done)})
        parent = ctl('parent', parent_approval)
        parent.plugins = SimpleNamespace(approval_children=lambda: tuple(
            c for key, c in host.controllers.items() if not host.tasks[key].done()))
        return parent, worker

    def test_worker_approval_is_surfaced_to_root(self):
        parent, worker = self.tree({'id': 'c1', 'decision': None})
        self.assertEqual(pending_approvals(parent), [worker])
        self.assertIs(approval_controller(parent, 'c1'), worker)

    def test_parent_first_and_decided_or_finished_ignored(self):
        parent, worker = self.tree({'id': 'c1', 'decision': None}, parent_approval={'id': 'p', 'decision': None})
        self.assertEqual(pending_approvals(parent)[0], parent)
        parent, _ = self.tree({'id': 'c1', 'decision': False})
        self.assertEqual(pending_approvals(parent), [])
        parent, _ = self.tree({'id': 'c1', 'decision': None}, worker_done=True)
        self.assertEqual(pending_approvals(parent), [])

    def test_facade_detaches_snapshots_and_routes_decision(self):
        parent, worker = self.tree({'id': 'c1', 'decision': None, 'args': {'path': 'x'}})
        facade = ApprovalFacade(parent)
        rows = facade.pending()
        self.assertEqual(rows[0]['session'], 'child')
        self.assertTrue(rows[0]['worker'])
        rows[0]['approval']['args']['path'] = 'changed'
        self.assertEqual(worker.approval['args']['path'], 'x')
        worker.decide_approval = Mock()
        self.assertEqual(facade.decide('c1', False), {'accepted': True})
        worker.decide_approval.assert_called_once_with('c1', False)

    def test_facade_rejects_ambiguous_stale_and_invalid(self):
        parent, worker = self.tree({'id': 'same', 'decision': None},
                                   parent_approval={'id': 'same', 'decision': None})
        facade = ApprovalFacade(parent)
        with self.assertRaises(ValueError):
            facade.decide('same', True)
        parent.approval = None
        worker.stop_requested = True
        with self.assertRaises(ValueError):
            facade.decide('same', False)
        worker.stop_requested = False
        with self.assertRaises(ValueError):
            facade.decide('same', 'once')

    def test_no_subagents_plugin(self):
        self.assertEqual(pending_approvals(ctl('solo')), [])


if __name__ == '__main__':
    unittest.main()
