

def soralgan_tool(kw: dict) -> str:
    """So'rovdagi yagona tool nomi. Sonnet 5.5 — `tool_choice` "auto" (majburiy tool 400), boshqa modellar — "tool"."""
    from app.anthropic_client import _between_tools_mi

    (tool,) = kw["tools"]
    if _between_tools_mi(kw["model"]):
        assert kw["tool_choice"] == {"type": "auto"} and kw["thinking"] == {"type": "between_tools"}
    else:
        assert kw["tool_choice"] == {"type": "tool", "name": tool["name"]} and kw["thinking"] == {"type": "disabled"}
    return tool["name"]
