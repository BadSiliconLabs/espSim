@echo off
rem The espSim MCP server (stdio): register this file's full path with your MCP client.
setlocal
cd /d "%~dp0"
"%~dp0.venv\Scripts\python.exe" -m espsim.mcp_server %*
