from pathlib import Path

from oh_my_minicode import paths


def test_workspace_paths_are_under_omn(tmp_path: Path):
    omn = paths.omn_dir(tmp_path)

    assert omn == tmp_path / ".omn"
    assert paths.mcp_config_path(tmp_path) == omn / "mcp.json"
    assert paths.acp_db_path(tmp_path) == omn / "acp.sqlite"
    assert paths.trace_export_path(tmp_path) == omn / "last.tkb"


def test_virtual_paths_are_centralized():
    assert paths.AGENTS_MD_PATH == "/AGENTS.md"
    assert paths.SKILLS_PATH == "/skills/"
    assert paths.CONVERSATION_HISTORY_PATH == "/conversation_history/"
    assert paths.LARGE_TOOL_RESULTS_PATH == "/large_tool_results/"
    assert paths.OMN_VIRTUAL_PATH == "/.omn"
