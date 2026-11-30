"""Check that every model in run_models answers through the gateway, before a paid run.

    python -m gateway.check config.yaml            # every model in run_models
    python -m gateway.check config.yaml gemma-4-31b

Each model gets one tiny request that offers one tool, so it also shows whether the model can
call tools. It costs a fraction of a cent per model. Exit code 0 means every model answered.
"""
from __future__ import annotations

import sys

from . import GatewayError, load_gateway

TOOLS = [{"type": "function", "function": {
    "name": "read_file", "description": "Read a file in the repository.",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                   "required": ["path"]}}}]
MESSAGES = [{"role": "user", "content": "Use the read_file tool to open README.md."}]


def check(gateway, names: list[str]) -> bool:
    all_ok = True
    for name in names:
        try:
            client = gateway.get_client(name)
            r = client.chat(list(MESSAGES), TOOLS)
        except GatewayError as e:
            all_ok = False
            print(f"FAIL  {name}: {e}")
            continue
        tool = r.tool_calls[0].name if r.tool_calls else "none (answered in text)"
        print(f"ok    {name}: host={client.host} served={r.model_served or '?'} tool call={tool} "
              f"tokens={r.tokens_in}+{r.tokens_out} cost=${r.cost_usd:.6f} time={r.seconds:.1f}s")
    return all_ok


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    gw = load_gateway(argv[1])
    names = argv[2:] or list(gw.config.get("run_models") or gw.names())
    return 0 if check(gw, names) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
