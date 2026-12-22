"""Deterministic model for integration tests, not an LLM."""
import asyncio
from collections import deque
from nova.core.types import ModelReply


class FakeModel:
    def __init__(self, replies, delay=0):
        self.replies = deque(replies)
        self.requests = []
        self.delay = delay

    def receipt_checkpoint(self):
        """Capture scripted replies changed by synchronous desktop submission."""
        return self.replies.copy()

    def restore_receipt_checkpoint(self, checkpoint):
        """Undo scripted reply changes when a desktop receipt fails."""
        self.replies = checkpoint.copy()

    async def generate(self, request):
        self.requests.append(request)
        await asyncio.sleep(self.delay)
        if not self.replies:
            raise RuntimeError('FakeModel script exhausted')
        reply = self.replies.popleft()
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            return await reply(request)
        if not isinstance(reply, ModelReply):
            raise TypeError('FakeModel requires ModelReply')
        return reply
