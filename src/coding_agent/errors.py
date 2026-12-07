class AgentError(Exception):
    """Base class for expected, user-facing failures."""


class CompactionError(AgentError):
    """Context compaction cannot produce a safe, useful model view."""


class SessionError(AgentError):
    """Base class for expected session storage and recovery failures."""


class SessionFormatError(SessionError):
    """A session record is invalid or uses an unsupported format."""


class SessionNotFoundError(SessionError):
    """No session matches the requested workspace."""


class SessionLockError(SessionError):
    """A session already has a writer or its lock cannot be managed."""


class SessionRecoveryError(SessionError):
    """A session is not at a boundary supported by this chapter."""


class ConfigurationError(AgentError):
    """Invalid CLI, environment, or runtime configuration."""


class ModelError(AgentError):
    """A model request failed without leaking provider payloads."""


class ModelAuthenticationError(ModelError):
    """Authentication or authorization failed."""


class ModelRequestError(ModelError):
    """The provider rejected a non-retryable request."""


class ContextOverflowError(ModelRequestError):
    """The provider explicitly rejected the request for context length."""


class ModelResponseError(ModelError):
    """The provider returned an unusable response."""


class ActionParseError(AgentError):
    """The model did not follow the M1 response protocol."""


class ExecutorError(AgentError):
    """A child process could not be started or managed."""


class AgentLimitError(AgentError):
    """An Agent safety limit stopped the run."""


class StepLimitExceeded(AgentLimitError):
    """The maximum number of model steps was reached."""


class TimeLimitExceeded(AgentLimitError):
    """The wall-clock budget was exhausted."""


class ConsecutiveErrorLimitExceeded(AgentLimitError):
    """The model did not recover within the consecutive-error budget."""
