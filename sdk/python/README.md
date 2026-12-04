# Agent Control Plane Python SDK

Submit tool calls through the governed `/v1` API instead of calling a tool directly.

```bash
pip install -e ".[dev]"
```

```python
from acp_sdk import GovernedClient, governed_tool

client = GovernedClient("http://localhost:8000", api_key)

@governed_tool(client, tool="email.send")
def send_email(to: str, subject: str, body: str = "") -> None:
    """A schema, not a local implementation: the control plane runs the handler."""

send_email("ops@example.com", "Deploy finished")
```

`GovernedClient` also exposes `submit_action`, `get_action`, `wait`, `decide` and `execute`
directly. See the repository README and `docs/decisions/0011-sdk-per-call-keys.md` for the
idempotency and execution model.

```bash
pytest -q
ruff check .
```
