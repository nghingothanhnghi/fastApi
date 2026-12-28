# app/user/utils/ws_revocation.py
# A WebSocket is authorized when it connects and can then stay open for hours. Wrap its serving loop in
# `while_allowed(...)`: the same access check is repeated, and the socket is closed (1008) once it fails
# (removed from the tenant, deactivated, tenant suspended, module off, device reassigned, token expired).
# Polling needs no event bus, so it also works with several workers. Access ends within WS_REVALIDATE_SECONDS.
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from typing import Callable, Optional

import anyio
from starlette.concurrency import run_in_threadpool
from starlette.status import WS_1008_POLICY_VIOLATION

logger = logging.getLogger(__name__)

REVALIDATE_SECONDS = float(os.getenv("WS_REVALIDATE_SECONDS", "15"))
MAX_FAILED_CHECKS = 3           # a database hiccup is tolerated; a check that keeps failing ends the socket


@asynccontextmanager
async def while_allowed(websocket, check: Callable[[], Optional[str]]):
    """`check` is blocking and returns a refusal reason, or None while access is still allowed.

    Put it INSIDE the handler's try/finally, so the cleanup in `finally` is not cancelled with the loop."""
    refused: list[str] = []

    async def watch(scope: anyio.CancelScope) -> None:
        failed = 0
        while True:
            await asyncio.sleep(REVALIDATE_SECONDS)
            try:
                reason = await run_in_threadpool(check)
                failed = 0
            except Exception:
                logger.exception("WebSocket access check failed")
                failed += 1
                reason = "Could not verify access" if failed >= MAX_FAILED_CHECKS else None
            if reason:
                refused.append(reason)
                scope.cancel()
                return

    with anyio.CancelScope() as scope:
        watcher = asyncio.create_task(watch(scope))
        try:
            yield
        finally:
            watcher.cancel()
    if refused:
        try:
            await websocket.close(code=WS_1008_POLICY_VIOLATION, reason=refused[0])
        except Exception:                     # the client already went away
            logger.debug("Revoked WebSocket was already closed", exc_info=True)
