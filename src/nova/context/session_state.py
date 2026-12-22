"""Append-only chronological projection of mutable session state (access_paths & unresolved_reviews)."""
from __future__ import annotations


class SessionStateContributor:
    """Emit minimal chronological deltas when session access_paths or unresolved_reviews change.

    Avoids mutating User[0] or prepending Message #2 mid-session, preserving KV-cache prefixes.
    """

    id = 'host.session_state'

    def __init__(self, store, session, *, access_paths_provider=None):
        self.store = store
        self.session = session
        self.access_paths_provider = access_paths_provider

    def _current_access_paths(self) -> list[dict]:
        if callable(self.access_paths_provider):
            raw = self.access_paths_provider()
        else:
            raw = self.store.access_paths(self.session)
        return sorted(
            ({'path': str(g['path']), 'mode': str(g['mode'])} for g in (raw or ())),
            key=lambda item: (item['path'], item['mode']),
        )

    def _folded_state(self, run, *, trimmed_seq=None):
        last_access = None
        last_reviews = None
        for payload in self.store.session_runtime_injections(run, trimmed_seq=trimmed_seq):
            if 'session_access_paths' in payload and isinstance(payload['session_access_paths'], list):
                last_access = payload['session_access_paths']
            if 'session_unresolved_reviews' in payload and isinstance(payload['session_unresolved_reviews'], list):
                last_reviews = payload['session_unresolved_reviews']
        return last_access, last_reviews

    def snapshots(self, run, *, trimmed_seq=None):
        items = []
        last_access, last_reviews = self._folded_state(run, trimmed_seq=trimmed_seq)

        access_paths = self._current_access_paths()
        if access_paths != (last_access or []):
            if access_paths or last_access is not None:
                items.append({
                    'message': {'role': 'user', 'content': {'session_state_delta': {
                        'access_paths': access_paths,
                    }}},
                    'source': {'session_access_paths': access_paths},
                })

        reviews = list(self.store.unresolved_reviews(self.session))
        if reviews != (last_reviews or []):
            if reviews:
                items.append({
                    'message': {'role': 'user', 'content': {'unresolved_execution': {
                        'run_ids': reviews,
                        'guidance': 'Historical uncertainty in this or an overlapping workspace. '
                                    'This is not a new task. Follow the latest user request. '
                                    'Before repeating potentially related actions, inspect their actual '
                                    'effects. Do not assume an interrupted operation never ran. '
                                    'Use context_page for audit details within host-authorized history scope; '
                                    'if a record is inaccessible, verify workspace state or ask the user '
                                    'when necessary.',
                    }}},
                    'source': {'session_unresolved_reviews': reviews},
                })
            elif last_reviews is not None:
                items.append({
                    'message': {'role': 'user', 'content': {'session_state_delta': {
                        'unresolved_reviews': [],
                    }}},
                    'source': {'session_unresolved_reviews': []},
                })
        return items
