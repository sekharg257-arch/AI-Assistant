"""Sprite Local MCP Server (`sprite_tools`) exposing all flagship Sprite tools."""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from sprite_camera import analyze_camera_view
from sprite_clipboard import SpriteClipboardMonitor
from sprite_code_ops import inspect_git_workspace as _inspect_git, search_local_code as _search_code
from sprite_contacts import CONTACTS as _CONTACTS, import_google_contacts_csv as _import_contacts_csv
from sprite_github import search_github_repos as _gh_search
from sprite_google_bridge import (
    get_upcoming_calendar_events as _cal_events,
    read_gmail_summary as _read_gmail,
    send_gmail_message as _send_gmail,
)
from sprite_knowledge import SpriteKnowledge
from sprite_messenger import compose_and_send_message as _compose_and_send
from sprite_ml_tools import (
    audit_csv_anomalies as _audit_csv_anomalies,
    feature_diagnostics,
    inspect_csv,
    query_csv_rows as _query_csv_rows,
    quick_baseline_model,
)
from sprite_navigator import SpriteNavigator
from sprite_presence import (
    start_meeting_session as _start_meeting,
    summarize_and_close_meeting as _summarize_meeting,
    sync_presence_state as _sync_presence,
)
from sprite_rag import SpriteLocalRAG
from sprite_research import (
    find_lightweight_simulations as _find_sims,
    generate_project_quiz as _project_quiz,
)
from sprite_safety import SAFETY_GATE
from sprite_tasks import SpriteTaskManager
from sprite_vision_act import see_and_act
from sprite_whatsapp_bridge import (
    open_whatsapp as _open_whatsapp,
    read_whatsapp_unread as _read_whatsapp,
    send_whatsapp_message as _send_whatsapp,
)

mcp = MCPServer(
    name="sprite_tools",
    instructions=(
        "Project Sprite MCP tools: autonomous see-and-act desktop takeover, "
        "secret-safe clipboard search, SQLite timers/tasks, GitHub repo explorer, "
        "local docs FTS5 RAG, 5-language Wikipedia, arXiv search, laptop control, and ML CSV tools."
    ),
)
_knowledge = SpriteKnowledge()
_navigator = SpriteNavigator()
_clipboard = SpriteClipboardMonitor()
_tasks = SpriteTaskManager()
_rag = SpriteLocalRAG()


@mcp.tool()
def see_and_act_screen(goal: str = "Describe what is on screen right now.", max_steps: int = 3, dry_run: bool = False) -> str:
    """Capture the Windows screen in memory and execute a vision action plan."""
    result = see_and_act(goal=goal, max_steps=max_steps, dry_run=dry_run)
    result_copy = {k: v for k, v in result.items() if k != "screenshot_b64"}
    return json.dumps(result_copy, indent=2, ensure_ascii=False)


@mcp.tool()
def search_clipboard(query: str = "", limit: int = 8) -> str:
    """Search secret-safe Windows clipboard history stored in SQLite FTS5 (sprite_clipboard.db)."""
    items = _clipboard.search(query, limit=limit)
    return json.dumps(items, indent=2, ensure_ascii=False)


@mcp.tool()
def manage_timers_tasks(action: str = "list", title: str = "", duration: str = "10m", task_id: int = 0) -> str:
    """Manage persistent timers and tasks: action='list'|'add_task'|'add_timer'|'complete'|'delete'."""
    act = action.strip().lower()
    if act == "add_timer":
        return json.dumps(_tasks.add_timer(duration, title or "Sprite Timer"), indent=2)
    if act == "add_task":
        return json.dumps(_tasks.add_task(title or "Sprite Task"), indent=2)
    if act == "complete" and task_id:
        return json.dumps({"completed": _tasks.complete_task(task_id), "task_id": task_id})
    if act == "delete" and task_id:
        return json.dumps({"deleted": _tasks.delete_task(task_id), "task_id": task_id})
    return json.dumps(_tasks.list_tasks(), indent=2, ensure_ascii=False)


@mcp.tool()
def search_github_repos(query: str, max_results: int = 5) -> str:
    """Search public GitHub repositories for open-source tools, libraries, and MCP integrations."""
    return json.dumps(_gh_search(query, max_results=max_results), indent=2, ensure_ascii=False)


@mcp.tool()
def search_local_docs(query: str, limit: int = 6, reindex: bool = False) -> str:
    """Search local workspace .md, .py, .txt, .json, and .csv files using SQLite FTS5 (0 MB VRAM)."""
    if reindex:
        _rag.index_directory()
    return json.dumps(_rag.search(query, limit=limit), indent=2, ensure_ascii=False)


@mcp.tool()
def wikipedia_search(topic: str, lang: str = "", offline_only: bool = False) -> str:
    """Query live English ('en'), Telugu ('te'), Tamil ('ta'), Malayalam ('ml'), or Kannada ('kn') Wikipedia with sprite_kb.db caching."""
    resolved_lang = lang.strip().lower() or None
    res = _knowledge.get_wikipedia(topic, lang=resolved_lang, offline_only=offline_only)
    return json.dumps(res.to_dict(), indent=2, ensure_ascii=False)


@mcp.tool()
def arxiv_search(query: str, max_results: int = 5) -> str:
    """Search arXiv for academic papers, abstracts, authors, and PDF links."""
    papers = _knowledge.search_arxiv(query, max_results=max_results)
    return json.dumps([p.to_dict() for p in papers], indent=2, ensure_ascii=False)


@mcp.tool()
def execute_laptop_task(action: str, args_json: str = "{}") -> str:
    """Execute a Windows laptop task (open_app, telemetry, focus_window, switch_window, type_text, analyze_csv, etc.)."""
    parsed = json.loads(args_json) if args_json.strip() else {}
    return _navigator.dispatch(action, parsed, knowledge=_knowledge)


@mcp.tool()
def analyze_csv_ml(file_path: str, target_col: str = "") -> str:
    """Inspect a CSV dataset, compute feature diagnostics, and optionally train a quick baseline model."""
    info = feature_diagnostics(file_path, target_col=target_col.strip())
    if target_col.strip():
        info["baseline_model"] = quick_baseline_model(file_path, target_col.strip())
    return json.dumps(info, indent=2, ensure_ascii=False)


@mcp.tool()
def query_csv_rows(
    file_path: str,
    column: str = "",
    op: str = "",
    value: str = "",
    mode: str = "head",
    n: int = 10,
    start: int = 0,
    end: int = 10,
    export_path: str = "",
) -> str:
    """Filter CSV/JSONL rows (==, !=, >, <, contains, isna), slice rows (head/tail/slice), and optionally export CSV."""
    res = _query_csv_rows(
        file_path=file_path,
        column=column.strip() or None,
        op=op.strip() or None,
        value=value,
        mode=mode,
        n=n,
        start=start,
        end=end,
        export_path=export_path.strip() or None,
    )
    return json.dumps(res, indent=2, ensure_ascii=False)


@mcp.tool()
def audit_csv_anomalies(file_path: str, z_thresh: float = 3.0) -> str:
    """Audit exact row indices for missing values, duplicate records, and z-score/IQR numeric outliers."""
    return json.dumps(_audit_csv_anomalies(file_path=file_path, z_thresh=z_thresh), indent=2, ensure_ascii=False)


@mcp.tool()
def see_camera(prompt: str = "Describe what you see through the camera.") -> str:
    """Capture a single webcam frame (auto-releasing LED) and describe what Sprite sees via vision AI."""
    result = analyze_camera_view(prompt=prompt)
    result_copy = {k: v for k, v in result.items() if k != "image_b64"}
    return json.dumps(result_copy, indent=2, ensure_ascii=False)


@mcp.tool()
def manage_files(action: str, path: str, content: str = "", pattern: str = "*", confirmed: bool = False) -> str:
    """Read, write, list, or delete local files/folders (`delete` enforces SpriteSafetyGate confirmation)."""
    act = action.strip().lower()
    if act == "read":
        return _navigator.read_local_file(path)
    if act == "write":
        return _navigator.write_local_file(path, content, append=False)
    if act == "append":
        return _navigator.write_local_file(path, content, append=True)
    if act == "list":
        return json.dumps(_navigator.list_local_files(path, pattern=pattern), indent=2, ensure_ascii=False)
    if act == "delete":
        return _navigator.delete_local_path(path, confirmed=confirmed)
    return f"Unknown manage_files action '{action}'."


@mcp.tool()
def confirm_pending_action(decision: str = "cancel") -> str:
    """Confirm ('confirm') or cancel ('cancel') a pending destructive action in SpriteSafetyGate."""
    executed, msg = SAFETY_GATE.resolve(decision)
    return json.dumps({"executed": executed, "message": msg, "pending": SAFETY_GATE.pending()}, indent=2)


@mcp.tool()
def inspect_git_workspace(repo_path: str = r"C:\SpriteAssistant") -> str:
    """Summarize git branch, modified files, recent commits, and diff stats in the workspace."""
    return json.dumps(_inspect_git(repo_path=repo_path), indent=2, ensure_ascii=False)


@mcp.tool()
def search_local_code(query: str, root_dir: str = r"C:\SpriteAssistant", max_matches: int = 25) -> str:
    """Fast regex search across .py, .js, .html, .md, .ps1, and .json workspace files."""
    return json.dumps(_search_code(query=query, root_dir=root_dir, max_matches=max_matches), indent=2, ensure_ascii=False)


@mcp.tool()
def read_gmail_summary(query: str = "is:unread", max_results: int = 5) -> str:
    """Summarize Gmail threads via Google API or active browser + screen vision."""
    return json.dumps(_read_gmail(query=query, max_results=max_results), indent=2, ensure_ascii=False)


@mcp.tool()
def send_gmail_message(to: str, subject: str, body: str, confirmed: bool = False) -> str:
    """Send an email via Gmail API or pre-filled Gmail compose URL (gated by SpriteSafetyGate)."""
    return json.dumps(_send_gmail(to=to, subject=subject, body=body, confirmed=confirmed), indent=2, ensure_ascii=False)


@mcp.tool()
def get_upcoming_calendar_events(hours_ahead: int = 24) -> str:
    """Fetch upcoming Google Calendar events for the next N hours."""
    return json.dumps(_cal_events(hours_ahead=hours_ahead), indent=2, ensure_ascii=False)


@mcp.tool()
def send_whatsapp_message(recipient: str, text: str, action: str = "send", confirmed: bool = False) -> str:
    """Open WhatsApp ('open'), read unread chats ('read'), or send a message ('send', gated by SpriteSafetyGate)."""
    act = action.strip().lower()
    if act == "open":
        return json.dumps(_open_whatsapp(), indent=2, ensure_ascii=False)
    if act == "read":
        res = _read_whatsapp()
        res_copy = {k: v for k, v in res.items() if k != "screenshot_b64"}
        return json.dumps(res_copy, indent=2, ensure_ascii=False)
    return json.dumps(_send_whatsapp(recipient=recipient, text=text, confirmed=confirmed), indent=2, ensure_ascii=False)


@mcp.tool()
def compose_and_send_message(
    recipient: str,
    topic: str,
    channel: str = "auto",
    tone: str = "auto",
    subject: str = "",
    confirmed: bool = False,
) -> str:
    """Draft tone-aware ('official'|'friendly'|'neutral') Gmail or WhatsApp message, gated by SpriteSafetyGate."""
    return json.dumps(
        _compose_and_send(
            recipient=recipient,
            topic=topic,
            channel=channel,
            tone=tone,
            subject=subject,
            confirmed=confirmed,
        ),
        indent=2,
        ensure_ascii=False,
    )


@mcp.tool()
def import_contacts_csv(csv_path: str = "") -> str:
    """Import Google Contacts CSV from Downloads, vault/inbox, or explicit csv_path into vault/contacts.json."""
    return json.dumps(_import_contacts_csv(csv_path=csv_path.strip() or None), indent=2, ensure_ascii=False)


@mcp.tool()
def lookup_contact(query_name: str) -> str:
    """Resolve saved contact by exact/first name, alias, relationship prefix, or fuzzy match."""
    rec = _CONTACTS.resolve_contact(query_name)
    return json.dumps({"found": rec is not None, "contact": rec}, indent=2, ensure_ascii=False)


@mcp.tool()
def find_lightweight_simulations(query: str, max_results: int = 3) -> str:
    """Recommend lightweight browser/cloud robotics, IoT & cloud simulators without overflowing local RAM."""
    return json.dumps(_find_sims(query, max_results=max_results), indent=2, ensure_ascii=False)


@mcp.tool()
def generate_project_quiz(topic: str = "", num_questions: int = 3) -> str:
    """Generate targeted technical quiz questions from non-ECE project docs & repositories."""
    return json.dumps(_project_quiz(topic=topic, num_questions=num_questions, rag=_rag), indent=2, ensure_ascii=False)


@mcp.tool()
def manage_presence_meeting(action: str = "sync", note: str = "") -> str:
    """Sync live PC presence ('sync'), start a meeting ('start'), or summarize meeting action items ('summarize')."""
    act = action.strip().lower()
    if act == "start":
        return json.dumps(_start_meeting(title=note or "Sync Call"), indent=2, ensure_ascii=False)
    if act == "summarize":
        return json.dumps(_summarize_meeting(extra_notes=note), indent=2, ensure_ascii=False)
    return json.dumps(_sync_presence(background=True), indent=2, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run(transport="stdio")
