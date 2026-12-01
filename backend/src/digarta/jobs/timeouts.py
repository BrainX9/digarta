"""Hard time limits for tasks (Procrastinate has none built in)."""

import asyncio
import functools
from collections.abc import Awaitable, Callable


def with_timeout[**P, R](
    seconds: float,
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Cancel the task after ``seconds``; the resulting ``TimeoutError`` triggers a retry."""

    def decorate(func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @functools.wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            async with asyncio.timeout(seconds):
                return await func(*args, **kwargs)

        return wrapper

    return decorate
