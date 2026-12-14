"""Thread pool shared by the serving implementations, with one instance per loop."""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import Context


class RequestExecutor(ThreadPoolExecutor):
    """Keep request bindings out of idle threads and unrelated jobs.

    On free-threaded CPython a thread inherits the context in which it starts.
    The first submission can therefore pin an entire request for the lifetime
    of a lazily created thread. Submit in an empty context and run each job in
    its own empty context so explicit bindings made by a job also expire.
    asyncio.to_thread supplies its own context wrapper and still propagates
    the submitting task's bindings for the duration of that call.
    """

    def submit[**P, T](self, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> Future[T]:
        def job() -> T:
            return Context().run(fn, *args, **kwargs)

        submit = super().submit

        def enqueue() -> Future[T]:
            return submit(job)

        return Context().run(enqueue)
