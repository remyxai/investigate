# Contributing to Investigate

## Running tests

```bash
pip install -e ".[test]"
pytest tests/ -q
```

The test suite covers the full investigation lifecycle, MCP server
surface, context projections, dispatch layer, capture integrity, and
the knowledge-reuse pipeline. The CI also builds a wheel and runs an
end-to-end smoke test from a clean virtual environment.

## Learning Contract export tests

Export tests require the optional `lc` extra:

```bash
pip install -e ".[test,lc]"
pytest tests/test_lc_export.py tests/test_knowledge_lifecycle.py -q
```

## Verifying your MCP install

```bash
python examples/mcp-walkthrough/walkthrough.py investigate-mcp
```

This runs a zero-cost, offline walkthrough against the real MCP server.
See [docs/verify-install.md](docs/verify-install.md) for per-client setup.

## Submitting client verification reports

We track which MCP clients work with Investigate. If you've verified
a client not yet in the matrix, open an issue using the
[client verification template](.github/ISSUE_TEMPLATE/client-verification.md).

## Code style

- Runtime: stdlib-only (no dependencies in the main `investigate` package).
- MCP server: depends on `mcp>=1.2,<2` (optional extra).
- Tests may use `pytest`, `PyYAML`, and `mcp` (test extras).
- Keep examples self-contained and synthetic.

## Reporting issues

- **Bugs**: open an issue with a minimal reproducing example.
- **Security**: see [SECURITY.md](SECURITY.md).
