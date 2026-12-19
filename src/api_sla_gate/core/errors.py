"""Exception types raised by api-sla-gate."""

from __future__ import annotations


class GateError(Exception):
    """Base class for all errors raised by api-sla-gate."""


class ConfigError(GateError, ValueError):
    """Invalid config file, option, budget, assertion or registry name."""


class GitHubError(GateError):
    """The GitHub API call for the pull request comment failed."""
