"""Runtime registry.

`AGENT_RUNTIME` selects the adapter. Registration is explicit so adding a new
runtime never requires touching orchestration code, and so tests can install a
stub for one test without leaking it into the next.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager

from yuno.core.config import Settings, get_settings
from yuno.core.errors import ValidationFailedError
from yuno.runtimes.base import AgentRuntime
from yuno.runtimes.fake import FAKE_RUNTIME_KIND, FakeRuntimeAdapter

RuntimeFactory = Callable[[Settings], AgentRuntime]

_FACTORIES: dict[str, RuntimeFactory] = {}
_INSTANCES: dict[str, AgentRuntime] = {}


def register_runtime(kind: str, factory: RuntimeFactory) -> None:
    _FACTORIES[kind] = factory
    _INSTANCES.pop(kind, None)


def get_runtime(settings: Settings | None = None) -> AgentRuntime:
    """Return the process-wide adapter for the configured runtime kind."""
    resolved = settings or get_settings()
    kind = resolved.agent_runtime

    cached = _INSTANCES.get(kind)
    if cached is not None:
        return cached

    factory = _FACTORIES.get(kind)
    if factory is None:
        raise ValidationFailedError(
            f"Unknown agent runtime '{kind}'.",
            details={"known": sorted(_FACTORIES)},
        )

    instance = factory(resolved)
    _INSTANCES[kind] = instance
    return instance


def reset_runtime_cache() -> None:
    """Drop cached adapter instances. Used between tests."""
    _INSTANCES.clear()


@contextmanager
def isolated_registry() -> Iterator[None]:
    """Restore the registry afterwards so a test's stub cannot leak."""
    original = dict(_FACTORIES)
    reset_runtime_cache()
    try:
        yield
    finally:
        _FACTORIES.clear()
        _FACTORIES.update(original)
        reset_runtime_cache()


def _build_fake(_settings: Settings) -> AgentRuntime:
    return FakeRuntimeAdapter()


def _build_openclaw(settings: Settings) -> AgentRuntime:
    # Imported lazily so a fake-runtime deployment never pays for the OpenClaw
    # package, and so an import error there cannot stop the app booting.
    from yuno.runtimes.openclaw import OPENCLAW_RUNTIME_KIND, build_openclaw_runtime

    del OPENCLAW_RUNTIME_KIND
    return build_openclaw_runtime(settings)


register_runtime(FAKE_RUNTIME_KIND, _build_fake)
register_runtime("openclaw", _build_openclaw)

# Both runtimes implement the same port, so `AGENT_RUNTIME` switches between
# them with no code change. Constructing either one is offline: a gateway that
# is unreachable shows up as a degraded readiness probe rather than a boot
# failure, so CRUD and run history stay available.

__all__ = [
    "RuntimeFactory",
    "get_runtime",
    "isolated_registry",
    "register_runtime",
    "reset_runtime_cache",
]
