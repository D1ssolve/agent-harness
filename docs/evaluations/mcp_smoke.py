"""Optional SDK integration probe. Run in an environment with mcp==2.3.0."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import time
import uuid

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    root = Path(__file__).resolve().parents[2]
    profile = json.loads((root / ".runtime/hermes-home/config.yaml").read_text())["mcp_servers"]["engineering"]
    with tempfile.TemporaryDirectory() as private:
        env = {**profile["env"], "HOME": private}
        params = StdioServerParameters(command=profile["command"], args=profile["args"], env=env)
        async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
            info = await client.initialize()
            inventory = await client.list_tools()
            print("MCP", info.protocol_version, sorted(t.name for t in inventory.tools))
            async def call(name, args):
                response = await client.call_tool(name, args)
                if response.is_error:
                    raise RuntimeError(response.content[0].text)
                return json.loads(response.content[0].text)
            print("OmO", await call("omo_health", {}))
            submission = {"job":"demo","request_id":uuid.uuid4().hex}
            task = await call("job_start", submission)
            run_id = task["run_id"]
            if (await call("job_start", submission))["run_id"] != run_id:
                raise RuntimeError("duplicate submission")
            deadline = time.monotonic() + 90
            while task["status"] in ("running","queued") and time.monotonic() < deadline:
                await asyncio.sleep(.2)
                task = await call("job_status", {"run_id":run_id})
            print("Run", {k:task.get(k) for k in ("run_id","status","reason","attempt","commit","elapsed_seconds","cost")})
            if task["status"] != "accepted":
                raise RuntimeError("fixture was not accepted")


if __name__ == "__main__":
    asyncio.run(main())
