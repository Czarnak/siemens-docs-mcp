"""The texts an agent sees before its first call: server instructions and tool definitions."""
import json
import re
from dataclasses import replace

import pytest
from mcp import Client

from siemens_docs_mcp.server import DEFAULT_HOSTS, Settings, build_server

# Every client pays for these texts on every turn. Before the guidance moved into the server
# instructions, the tool definitions alone were 7293 characters (measured 2026-12-25).
MAX_TOOL_CHARS = 6000  # raised from 5400 for a fifth tool, read_datasheet
MAX_TOTAL_CHARS = 7900  # raised from 7293 for the same reason
MAX_ADVISORIES_CHARS = 1200  # check_advisories, for those who turn it on
# Our own budget. Claude Code cuts server instructions at 4096 characters by default, so this leaves
# room for extra hosts.
MAX_INSTRUCTIONS_CHARS = 2048


@pytest.fixture
def settings():
    return Settings((*DEFAULT_HOSTS, "docs.example.com"), "de-DE", 0.0)


async def _texts(catalog, settings):
    async with Client(build_server(catalog, settings)) as client:
        return client.instructions or "", {t.name: t for t in (await client.list_tools()).tools}


def _definition_chars(tool) -> int:
    return len(json.dumps(tool.model_dump(mode="json", by_alias=True, exclude_none=True), ensure_ascii=False))


@pytest.mark.anyio
async def test_instructions_teach_search_and_reading(catalog, settings):
    instructions, _ = await _texts(catalog, settings)
    for topic in ("keywords", '"80C8"', "`version`", "`scope`", "outline", "`section`", "code"):
        assert topic in instructions, topic


@pytest.mark.anyio
async def test_instructions_name_configured_hosts_and_locale(catalog, settings):
    instructions, _ = await _texts(catalog, settings)
    for value in (*settings.hosts, settings.locale):
        assert value in instructions, value


@pytest.mark.anyio
@pytest.mark.parametrize("advisories", [False, True])
async def test_instructions_only_name_real_tools_and_parameters(catalog, settings, advisories):
    """Renaming a parameter must not leave the guidance pointing at the old name."""
    settings = replace(settings, advisories=advisories)
    instructions, tools = await _texts(catalog, settings)
    known = set(tools).union(*(t.input_schema["properties"] for t in tools.values()))
    named = set(re.findall(r"`(\w+)`", instructions))
    assert named and named <= known, named - known


@pytest.mark.anyio
async def test_descriptions_stand_alone_without_instructions(catalog, settings):
    """Some clients ignore server instructions, so each description keeps what a first call needs."""
    _, tools = await _texts(catalog, settings)
    for name in ("read_page", "get_toc"):
        assert "tia:<mapId>" in tools[name].description, name
    for name in ("search_docs", "list_publications"):  # the tools with a `host` parameter
        assert all(host in tools[name].description for host in settings.hosts), name
    assert "quotes" in tools["search_docs"].description


@pytest.mark.anyio
async def test_guidance_size_budget(catalog):
    instructions, tools = await _texts(catalog, Settings(DEFAULT_HOSTS, "en-US", 0.0))
    definitions = sum(_definition_chars(t) for t in tools.values())
    assert len(instructions) <= MAX_INSTRUCTIONS_CHARS
    assert definitions <= MAX_TOOL_CHARS
    assert definitions + len(instructions) < MAX_TOTAL_CHARS


@pytest.mark.anyio
async def test_optional_tool_costs_nothing_while_it_is_off(catalog):
    off = Settings(DEFAULT_HOSTS, "en-US", 0.0)
    instructions, tools = await _texts(catalog, off)
    assert "check_advisories" not in tools
    assert "advisories" not in instructions
    more_instructions, more_tools = await _texts(catalog, replace(off, advisories=True))
    assert _definition_chars(more_tools["check_advisories"]) <= MAX_ADVISORIES_CHARS
    assert len(more_instructions) <= MAX_INSTRUCTIONS_CHARS + 250
