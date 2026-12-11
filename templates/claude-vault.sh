#!/bin/sh
exec claude --strict-mcp-config --mcp-config .mcp.json --setting-sources project "$@"
