# Contributing

Thanks for helping! Issues and pull requests are welcome.

## Setup

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e . ruff mypy types-PyYAML build twine pytest
```

## Checks

```bash
ruff check .
ruff format --check .
mypy
pytest
python -m build && twine check dist/*
```

The tests include unit tests for config loading and environment interpolation, JSON paths, JSON Schema, percentiles, registries and reporters, end-to-end tests against a local HTTP server with delays, HTTP 500 responses and timeouts, mock GitHub API tests for creating and updating the pull request comment, and CLI exit-code tests. The CI workflow also runs action.yml itself against a local server.

## Layout

| Path | What |
| --- | --- |
| action.yml | Composite GitHub Action |
| src/api_sla_gate/cli.py | Command line interface |
| src/api_sla_gate/core/config.py | Config loading, validation, interpolation, secret redaction |
| src/api_sla_gate/core/models.py, stats.py, evaluators.py, engine.py | SLA model shared with pytest-sla |
| src/api_sla_gate/core/assertions.py | Built-in assertions and the assertion registry |
| src/api_sla_gate/core/jsonpath.py, schema.py | JSON path lookup and JSON Schema subset |
| src/api_sla_gate/core/http.py, runner.py | HTTP probes and check execution |
| src/api_sla_gate/core/reporters.py | Terminal, JSON and Markdown reporters and the reporter registry |
| src/api_sla_gate/core/github.py | Job summary and pull request comment |
| tests/ | Tests |

## Pull request guidelines

- Use Conventional Commits (feat:, fix:, docs:).
- Add or update tests for behaviour changes.
- Keep PyYAML as the only required runtime dependency.
- Do not rename released config keys, CLI options, action inputs/outputs or registry ids.
