"""Front-end tests run the real action engine on a fake desktop with a throwaway memory store.

chat and handsfree build the engine with ``noria.agent.loop.build_engine``; ``isolate`` wraps it so
no test touches the Windows desktop, the browser bridge pipe, the user's policy file, the
default-browser setting or the user's own memory. Everything else is the real engine.
"""

from pathlib import Path
import tempfile
from unittest.mock import patch

from noria.agent import loop
from noria.agent.policy import Policy
from noria.memory.store import MemoryStore
from noria.tools.fake import FakeDesktop

_REAL_BUILD = loop.build_engine


class FakeProtector:
    """Reversible and visibly not plain text, like DPAPI."""

    def protect(self, data: bytes) -> bytes:
        return b"AQ1" + bytes(b ^ 0x5A for b in data)

    def unprotect(self, data: bytes) -> bytes:
        if not data.startswith(b"AQ1"):
            raise ValueError("not ours")
        return bytes(b ^ 0x5A for b in data[3:])


def engine_for(client, *, model="m", settings=None, desktop=None):
    """The real engine on a fake desktop around a (mocked) Ollama client, without memory."""
    from noria.agent.context import ToolContext
    from noria.brain.ollama import GenerationSettings
    from noria.tools import build_registry
    from noria.tools.app_index import AppIndex
    desktop = desktop if desktop is not None else FakeDesktop()
    context = ToolContext(desktop=desktop, apps=AppIndex(desktop.app_entries, clock=desktop.monotonic), policy=Policy())
    return loop.AgentEngine(client, model=model, settings=settings if settings is not None else GenerationSettings(),
                            registry=build_registry(memory=False), context=context)


def respond(client, text, **options):
    """One rendered chat turn (``chat._respond_agent``) through a fresh engine; returns (engine, result)."""
    from noria import chat
    engine = engine_for(client)
    return engine, chat._respond_agent(engine, text, **options)


def isolate(testcase, *, desktop=None):
    """Patch build_engine for this test; returns the fake desktop the engine will drive."""
    desktop = desktop if desktop is not None else FakeDesktop()
    folder = tempfile.TemporaryDirectory()
    testcase.addCleanup(folder.cleanup)

    def build(client, **options):
        options.setdefault("desktop", desktop)
        options.setdefault("policy", Policy())
        if options.get("memory", True):
            options.setdefault("memory_store", MemoryStore(Path(folder.name) / "memory.bin", FakeProtector()))
        return _REAL_BUILD(client, **options)

    for target, kwargs in (("noria.agent.loop.build_engine", {"side_effect": build}),
                           ("noria.tools.web.read_preferred_browser", {"return_value": None})):
        manager = patch(target, **kwargs)
        manager.start()
        testcase.addCleanup(manager.stop)
    return desktop
