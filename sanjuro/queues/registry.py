"""The queues this server has: each declared `Queue`, bound to who owns it (a plugin, by name) and its key,
`"<owner>.<name>"`. The plugin host adds its plugins' (`sources`); the core could add its own the same way."""

from contextlib import nullcontext
from dataclasses import dataclass

from . import Queue

# Callables returning `[Bound]`: the plugin host's (`plugin_host.queue_sources`).
sources = []


@dataclass(frozen=True)
class Bound:
    key: str
    owner: str
    spec: Queue

    def context(self):
        """The plugin's context (`PluginContext`), passed to the queue's functions."""
        from ..plugin_host import context

        return context(self.owner)

    def scope(self):
        """Its functions run in the plugin's database scope."""
        from ..plugin_host import registry

        return self.context().scope() if self.owner in registry.available() else nullcontext()

    def enabled(self):
        from ..plugin_host import state

        return state.enabled(self.owner)

    def lacks_libraries(self):
        """Whether its plugin still waits for the Python packages its programs use."""
        from ..plugin_host import libraries

        return libraries.missing(self.owner)

    def call(self, fn, *args, **kwargs):
        """One of the queue's functions, in the plugin's scope, with its context first."""
        with self.scope():
            return fn(self.context(), *args, **kwargs)


def bind(owner, spec):
    return Bound(f"{owner}.{spec.name}", owner, spec)


def every():
    """`{key: Bound}`, in the order they were declared."""
    found = {}
    for source in sources:
        for bound in source():
            found[bound.key] = bound
    return found


def get(key):
    return every().get(key)


def of(owner):
    """An owner's queues, in its manifest's order."""
    return [b for b in every().values() if b.owner == owner]
