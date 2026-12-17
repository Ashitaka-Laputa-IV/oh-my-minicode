"""工作区路径和虚拟路径的统一来源。"""

from pathlib import Path

OMN_DIR_NAME = ".omn"
MCP_CONFIG_FILENAME = "mcp.json"
ACP_DB_FILENAME = "acp.sqlite"
TRACE_EXPORT_FILENAME = "last.tkb"
OMN_GITIGNORE_FILENAME = ".gitignore"
SKILLS_DIR_NAME = "skills"

AGENTS_MD_PATH = "/AGENTS.md"
SKILLS_PATH = f"/{SKILLS_DIR_NAME}/"
CONVERSATION_HISTORY_PATH = "/conversation_history/"
LARGE_TOOL_RESULTS_PATH = "/large_tool_results/"
OMN_VIRTUAL_PATH = f"/{OMN_DIR_NAME}"


def omn_dir(workspace: Path) -> Path:
    """返回工作区的 `.omn` 目录路径，不创建目录。"""
    return workspace / OMN_DIR_NAME


def mcp_config_path(workspace: Path) -> Path:
    """返回工作区 MCP 配置路径。"""
    return omn_dir(workspace) / MCP_CONFIG_FILENAME


def acp_db_path(workspace: Path) -> Path:
    """返回工作区 ACP checkpoint 数据库路径。"""
    return omn_dir(workspace) / ACP_DB_FILENAME


def trace_export_path(workspace: Path) -> Path:
    """返回工作区 Tracekit 导出路径。"""
    return omn_dir(workspace) / TRACE_EXPORT_FILENAME
