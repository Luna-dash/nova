"""Host-owned work binding contract; ordinary delegation has no project authority."""


class NoWorkContext:
    allows_binding = False

    def prepare(self, attempt, mode):
        if attempt is not None:
            raise ValueError('Project work context is not configured')
        return None

    def bind(self, attempt, delegation, prepared):
        self.prepare(attempt, None)

    def task_card(self, attempt):
        self.prepare(attempt, None)
        return {}

    def workspace(self, record):
        return None

    def settle(self, delegation, status):
        return None
