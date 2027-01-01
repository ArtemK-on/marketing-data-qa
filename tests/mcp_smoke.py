"""Optional end-to-end protocol smoke test; install requirements-mcp.txt."""
import asyncio
from datetime import date
import json
from pathlib import Path
import sys
import tempfile
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from marketing_data_qa.sync import connect_db, DemoConnector, sync_once


async def main():
    with tempfile.TemporaryDirectory() as temp:
        dbpath=Path(temp)/"data.sqlite"
        db=connect_db(dbpath)
        sync_once(db,"demo",DemoConnector(),date(2026,11,1),date(2026,11,2))
        db.close()
        params=StdioServerParameters(command=sys.executable,args=["-m","marketing_data_qa.mcp_server","--db",str(dbpath),"--provider","demo","--account","0000000000"])
        async with stdio_client(params) as (read,write):
            async with ClientSession(read,write) as session:
                await session.initialize()
                tools=await session.list_tools()
                assert {t.name for t in tools.tools}=={"sync_health","spend_summary"}
                assert all(t.annotations.readOnlyHint for t in tools.tools)
                result=await session.call_tool("spend_summary",{"start":"2026-11-01","end":"2026-11-03"})
                assert not result.isError
                data=result.structuredContent or json.loads(result.content[0].text)
                assert data["days_covered_by_successful_fetch"]==2
                assert not data["coverage_complete"]
                assert data["days_covered_by_metadata_verified_fetch"]==2
                assert not data["metadata_verified_coverage_complete"]
                assert data["last_successful_account_metadata"]["timezone"]=="UTC"
                assert data["spend_by_currency"][0]["spend"]=="25"
                status=await session.call_tool("sync_health",{})
                assert not status.isError
                health=status.structuredContent or json.loads(status.content[0].text)
                assert health["latest_run"]["status"]=="success"
                assert health["last_successful_account_metadata"]["currency"]=="USD"
        print("MCP initialize, list_tools and both read-only calls passed.")


if __name__ == "__main__":
    asyncio.run(main())
