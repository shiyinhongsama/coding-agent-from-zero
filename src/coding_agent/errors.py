class AgentError(Exception):
    """Base class for expected, user-facing failures."""


class ConfigurationError(AgentError):
    """Invalid CLI, environment, or runtime configuration."""


class ModelError(AgentError):
    """A model request failed without leaking provider payloads."""


class ModelAuthenticationError(ModelError):
    """Authentication or authorization failed."""


class ModelRequestError(ModelError):
    """The provider rejected a non-retryable request."""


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
