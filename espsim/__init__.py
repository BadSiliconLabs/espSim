"""espSim: a desktop suite for developing ESP32 projects against a simulation.

The package splits into a Qt-free core (project model, builder, simulation session,
signal analysis, flasher, workspace service) and the GUI in `espsim.gui`. The MCP server
(`espsim.mcp_server`) drives the same core, either through a running GUI (so the user sees
what the agent does) or headless.
"""
__version__ = "0.4.0"
