.PHONY: sync check smoke

PYTHON := $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
RUFF := $(if $(wildcard .venv/bin/ruff),.venv/bin/ruff,ruff)
PYTEST := $(if $(wildcard .venv/bin/pytest),.venv/bin/pytest,pytest)
FORKOPS := $(if $(wildcard .venv/bin/forkops),.venv/bin/forkops,forkops)
FORKOPS_MCP := $(if $(wildcard .venv/bin/forkops-mcp),.venv/bin/forkops-mcp,forkops-mcp)

sync:
	@git fetch --prune origin
	@if [ "$$(git rev-parse --abbrev-ref HEAD)" = "main" ]; then \
		git merge --ff-only origin/main; \
	else \
		git fetch origin main:main; \
		echo "Fast-forwarded local main to origin/main (staying on $$(git rev-parse --abbrev-ref HEAD))"; \
	fi
	@git status -sb

check:
	$(RUFF) check .
	$(PYTEST) -q -rs
	cd ui && npm test

smoke:
	$(FORKOPS) --version
	@printf '%s\n' \
		"import anyio" \
		"from mcp import ClientSession, StdioServerParameters" \
		"from mcp.client.stdio import stdio_client" \
		"async def smoke():" \
		"    params = StdioServerParameters(command='$(FORKOPS_MCP)', args=['--demo'])" \
		"    async with stdio_client(params) as (r, w):" \
		"        async with ClientSession(r, w) as s:" \
		"            await s.initialize()" \
		"            tools = await s.list_tools()" \
		"            lp = await s.call_tool('list_packages', {})" \
		"            rp = await s.call_tool('run_package', {'package': 'sales_analytics', 'include_ui': False})" \
		"            sf = await s.call_tool('run_package', {'package': 'sales_forecast', 'include_ui': False})" \
		"            assert len(tools.tools) == 30, f'Expected 30 tools, got {len(tools.tools)}'" \
		"            assert lp.structured_content['count'] == 2" \
		"            assert rp.structured_content['package']['citation'] == 'sales_analytics@v1'" \
		"            assert sf.structured_content['package']['citation'] == 'sales_forecast@v1'" \
		"            print(f'smoke ok: {len(tools.tools)} tools, {lp.structured_content[\"count\"]} packages, sales_analytics@v1 + sales_forecast@v1')" \
		"anyio.run(smoke)" \
		| $(PYTHON) -
