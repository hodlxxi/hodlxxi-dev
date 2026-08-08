"""Domain errors surfaced by the control plane."""


class HodlDevError(Exception):
    """Base class for expected control-plane failures."""


class StateValidationError(HodlDevError):
    """Persisted or constructed state violates the schema."""


class PersistenceError(HodlDevError):
    """A run could not be created, saved, or loaded."""


class RoutingError(HodlDevError):
    """A requested checkpoint is invalid for the current phase."""


class WorkspaceError(HodlDevError):
    """A source repository or isolated workspace is invalid."""


class ExecutorError(HodlDevError):
    """An agent executor was unavailable or failed safely."""


class ExecutorTimeoutError(ExecutorError):
    """An agent invocation exceeded its configured deadline."""


class VerificationError(HodlDevError):
    """A proposed verification command could not be proven safe."""
