"""
Tools configuration and implementation for the agent.

Key goals:
- Tool schemas must match Python function signatures/defaults because `strict=True`.
- Avoid import-time crashes and bad module paths.
- Provide robust, readable tool outputs for the frontend.
"""

from __future__ import annotations

import asyncio
import ast
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Annotated, Optional, Dict, Any, List, Union
from uuid import uuid4

import nbformat
import nltk
from duckduckgo_search import DDGS
from langdetect import detect
from sumy.parsers.plaintext import PlaintextParser
from sumy.nlp.stemmers import Stemmer
from sumy.nlp.tokenizers import Tokenizer
from sumy.summarizers.lsa import LsaSummarizer
from sumy.utils import get_stop_words

from src.agents.screenshot_utils import take_screenshot, take_screenshot_sync
from src.agents.state import get_manager
from src.agents.web_scraper import process_urls, validate_url

logger = logging.getLogger(__name__)


# -----------------------------
# Helper result type
# -----------------------------
@dataclass
class NotebookEditResult:
    success: bool
    message: str
    cell_content: Optional[str] = None

    def __str__(self) -> str:
        if self.success:
            return self.message + (f"\nContent:\n{self.cell_content}" if self.cell_content else "")
        return f"Error: {self.message}"


# -----------------------------
# Notebook access
# -----------------------------
def get_notebook() -> Dict[str, Any]:
    """Get direct reference to the notebook content in memory."""
    manager = get_manager()
    if manager is None:
        logger.error("Manager is None!")
        raise RuntimeError("Manager not initialized")

    content = manager.get_notebook_content()
    if not content:
        logger.warning("Notebook content is empty or not yet loaded.")
    elif isinstance(content, dict):
        _ensure_notebook_cell_ids(content)
    return content


def _ensure_notebook_cell_ids(notebook: Dict[str, Any]) -> None:
    """Ensure every cell has a stable ID so tools can target cells safely."""
    cells = notebook.get("cells", [])
    if not isinstance(cells, list):
        return
    for cell in cells:
        if isinstance(cell, dict) and not cell.get("id"):
            cell["id"] = str(uuid4())


def _find_cell_index_by_id(notebook: Dict[str, Any], cell_id: str) -> int:
    cells = notebook.get("cells", [])
    for index, cell in enumerate(cells):
        if str(cell.get("id")) == cell_id:
            return index
    return -1


def _normalize_source(content: Union[str, List[str]]) -> List[str]:
    if isinstance(content, list):
        return [str(line) for line in content]
    return [str(content)]


def save_notebook(notebook: nbformat.NotebookNode, notebook_path: str) -> None:
    """Save the notebook to file."""
    with open(notebook_path, "w", encoding="utf-8") as f:
        nbformat.write(notebook, f)


# -----------------------------
# Summarization helpers
# -----------------------------
def summarize_code(code: str) -> str:
    """
    Summarize Python code using AST: imports, functions, classes, assignments, top-level expressions.
    """
    try:
        tree = ast.parse(code)
        summaries: List[str] = []

        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    summaries.append(
                        f"Import: {alias.name}" + (f" as {alias.asname}" if alias.asname else "")
                    )

            elif isinstance(node, ast.ImportFrom):
                module = node.module or "(current directory)"
                for alias in node.names:
                    summaries.append(
                        f"From {module} import {alias.name}"
                        + (f" as {alias.asname}" if alias.asname else "")
                    )

            elif isinstance(node, ast.FunctionDef):
                summaries.append(
                    f"Function `{node.name}`: {ast.get_docstring(node) or 'No docstring provided'}"
                )

            elif isinstance(node, ast.ClassDef):
                summaries.append(
                    f"Class `{node.name}`: {ast.get_docstring(node) or 'No docstring provided'}"
                )

            elif isinstance(node, ast.Assign):
                try:
                    targets = [ast.unparse(target) for target in node.targets]
                    summaries.append(f"Assignment: {' = '.join(targets)}")
                except Exception:
                    summaries.append("Assignment: <unparseable>")

            elif isinstance(node, ast.Expr):
                try:
                    expr = ast.unparse(node.value)
                    summaries.append(f"Expression: {expr}")
                except Exception:
                    summaries.append("Expression: <unparseable>")

        return "\n".join(summaries) if summaries else "No significant code structure found."

    except Exception as e:
        return f"Error summarizing code: {str(e)}"


def _ensure_nltk_resource(resource: str, download_name: Optional[str] = None) -> None:
    """
    Ensure a specific NLTK resource exists; download if missing.
    """
    try:
        nltk.data.find(resource)
    except LookupError:
        nltk.download(download_name or resource.split("/")[-1])


def get_summary(text: str, word_count: int = 10) -> str:
    """
    Generate a 1-sentence summary using sumy LSA.
    Includes language detection; special handling for Chinese sentence splitting.
    """
    if not text or not text.strip():
        return "<empty>"

    # Ensure common tokenizer resources
    _ensure_nltk_resource("tokenizers/punkt", "punkt")

    # Some environments require punkt_tab; keep your original logic but make it safe
    try:
        _ensure_nltk_resource("tokenizers/punkt_tab", "punkt_tab")
    except Exception:
        # Not always present; ignore if it fails
        pass

    try:
        lang_code = detect(text)
        logger.info(f"Detected language code: {lang_code}")

        lang_map = {
            "ca": "catalan",
            "en": "english",
            "zh-cn": "chinese",
            "zh-tw": "chinese",
            "es": "spanish",
            "fr": "french",
            "de": "german",
            "it": "italian",
            "nl": "dutch",
            "pt": "portuguese",
        }
        lang = lang_map.get(lang_code, "english")
        logger.info(f"Mapped language: {lang}")

        if lang == "chinese":
            sentences = re.split(r"[。！？]", text)
            sentences = [s.strip() for s in sentences if s.strip()]
            processed_text = "\n".join(sentences) if sentences else text
        else:
            processed_text = text

        try:
            parser = PlaintextParser.from_string(processed_text, Tokenizer(lang))
            stemmer = Stemmer(lang)
            summarizer = LsaSummarizer(stemmer)
            summarizer.stop_words = get_stop_words(lang)

            summary_sentences = summarizer(parser.document, 1)
            summary = " ".join(str(s) for s in summary_sentences).strip()
            if summary:
                return summary

            # fallback if sumy returns empty
            words = text.split()
            return " ".join(words[:word_count]) + ("..." if len(words) > word_count else "")

        except ValueError as ve:
            logger.error(f"Sumy processing error: {ve}")
            words = text.split()
            return " ".join(words[:word_count]) + ("..." if len(words) > word_count else "")

    except Exception as e:
        logger.error(f"Summarization error: {str(e)}")
        return text.strip()[:80] + ("..." if len(text.strip()) > 80 else "")


# -----------------------------
# Notebook tools
# -----------------------------
def list_notebook_cells() -> str:
    """List index, cell type and summary of each notebook cell."""
    try:
        notebook = get_notebook()
        if not notebook or "cells" not in notebook:
            return "No notebook loaded in memory"

        toc: List[str] = []
        for idx, cell in enumerate(notebook["cells"]):
            cell_type = cell.get("cell_type", "unknown")
            source = cell.get("source", "")

            if isinstance(source, list):
                source_text = "".join(source).strip()
            else:
                source_text = str(source).strip()

            if not source_text:
                summary = "<empty cell>"
            else:
                try:
                    if cell_type == "code":
                        summary = summarize_code(source_text)
                    else:
                        summary = get_summary(source_text, word_count=12)
                except Exception as e:
                    logger.error(f"Error generating summary for cell {idx}: {str(e)}")
                    summary = "<error generating summary>"

            cell_id = str(cell.get("id", "<missing-id>"))
            toc.append(f"[cell {idx}] id={cell_id} {cell_type}: {summary}")

        return "\n".join(toc)

    except Exception as e:
        logger.error(f"Error generating table of contents: {str(e)}")
        return f"Error generating table of contents: {str(e)}"


def get_multiple_cells(cell_indices: List[int]) -> str:
    """Get the content of multiple cells in the notebook in a structured format."""
    try:
        if len(cell_indices) > 10:
            return "Too many cells requested. Please request 10 or fewer cells at once."

        notebook = get_notebook()
        if not notebook or "cells" not in notebook:
            return "No notebook loaded in memory"

        formatted_cells: List[str] = []
        for idx in cell_indices:
            if 0 <= idx < len(notebook["cells"]):
                cell = notebook["cells"][idx]
                cell_type = cell.get("cell_type", "unknown")
                cell_content = cell.get("source", "")

                if isinstance(cell_content, list):
                    cell_content = "".join(cell_content)

                cell_text = str(cell_content).strip()
                if cell_text:
                    cell_id = str(cell.get("id", "<missing-id>"))
                    formatted_cells.append(
                        f"<cell index='{idx}' id='{cell_id}' type='{cell_type}'>\n{cell_text}\n</cell>"
                    )
                else:
                    cell_id = str(cell.get("id", "<missing-id>"))
                    formatted_cells.append(
                        f"<cell index='{idx}' id='{cell_id}' type='{cell_type}'>\n<empty>\n</cell>"
                    )
            else:
                formatted_cells.append(f"[Cell {idx} - out of range]")

        return "\n".join(formatted_cells)

    except Exception as e:
        return f"Error getting cells: {str(e)}"


async def update_cell(
    cell_id: Annotated[str, "Stable ID of the cell to update"],
    content: Annotated[str, "New content for the cell"],
    cell_type: Annotated[str, "Type of cell ('markdown' or 'code')"] = "code",
) -> str:
    """Propose an update to a cell's content identified by stable cell ID."""
    try:
        notebook = get_notebook()
        manager = get_manager()
        if manager is None:
            return str(NotebookEditResult(False, "Manager not initialized"))

        if not notebook or "cells" not in notebook:
            return str(NotebookEditResult(False, "No notebook loaded in memory"))

        cell_index = _find_cell_index_by_id(notebook, cell_id)
        if cell_index < 0:
            return str(NotebookEditResult(False, f"Cell ID {cell_id} not found"))

        cell = notebook["cells"][cell_index]
        old_content = cell.get("source", "")

        changes = [
            {
                "type": "update",
                "cell_id": cell_id,
                "index": cell_index,
                "old_content": old_content,
                "new_content": _normalize_source(content),
                "cell_type": cell_type,
            }
        ]

        data = {"type": "propose_changes", "changes": changes}
        await manager.broadcast(data)

        return str(NotebookEditResult(True, "Changes proposed successfully"))

    except Exception as e:
        return str(NotebookEditResult(False, f"Failed to propose cell update: {str(e)}"))


async def insert_cell(
    anchor_cell_id: Annotated[str, "Cell ID to insert relative to"],
    position: Annotated[str, "Insert position relative to anchor ('before' or 'after')"],
    content: Annotated[str, "Content for the inserted cell"],
    cell_type: Annotated[str, "Type of cell ('markdown' or 'code')"] = "code",
) -> str:
    """Propose insertion of a new cell before or after an existing anchor cell."""
    try:
        notebook = get_notebook()
        manager = get_manager()
        if manager is None:
            return str(NotebookEditResult(False, "Manager not initialized"))

        if not notebook or "cells" not in notebook:
            return str(NotebookEditResult(False, "No notebook loaded in memory"))

        if position not in ["before", "after"]:
            return str(NotebookEditResult(False, "position must be 'before' or 'after'"))

        anchor_index = _find_cell_index_by_id(notebook, anchor_cell_id)
        if anchor_index < 0:
            return str(NotebookEditResult(False, f"Anchor cell ID {anchor_cell_id} not found"))

        new_cell_id = str(uuid4())
        new_cell = {
            "id": new_cell_id,
            "cell_type": cell_type,
            "source": _normalize_source(content),
            "metadata": {},
            "outputs": [] if cell_type == "code" else None,
            "execution_count": None if cell_type == "code" else None,
        }
        if cell_type != "code":
            new_cell.pop("outputs", None)
            new_cell.pop("execution_count", None)

        changes = [
            {
                "type": "insert",
                "anchor_cell_id": anchor_cell_id,
                "position": position,
                "index": anchor_index,
                "cell_id": new_cell_id,
                "cell_type": cell_type,
                "new_content": new_cell["source"],
                "new_cell": new_cell,
            }
        ]

        await manager.broadcast({"type": "propose_changes", "changes": changes})
        return str(NotebookEditResult(True, "Insert change proposed successfully"))

    except Exception as e:
        return str(NotebookEditResult(False, f"Failed to propose cell insert: {str(e)}"))


async def delete_cell(cell_id: Annotated[str, "Stable ID of the cell to delete"]) -> str:
    """Propose deletion of a cell identified by stable cell ID."""
    try:
        notebook = get_notebook()
        manager = get_manager()
        if manager is None:
            return str(NotebookEditResult(False, "Manager not initialized"))

        if not notebook or "cells" not in notebook:
            return str(NotebookEditResult(False, "No notebook loaded in memory"))

        cell_index = _find_cell_index_by_id(notebook, cell_id)
        if cell_index < 0:
            return str(NotebookEditResult(False, f"Cell ID {cell_id} not found"))

        old_cell = notebook["cells"][cell_index]
        changes = [
            {
                "type": "delete",
                "cell_id": cell_id,
                "index": cell_index,
                "cell_type": old_cell.get("cell_type", "code"),
                "old_content": old_cell.get("source", []),
                "old_cell": old_cell,
            }
        ]

        await manager.broadcast({"type": "propose_changes", "changes": changes})
        return str(NotebookEditResult(True, "Delete change proposed successfully"))

    except Exception as e:
        return str(NotebookEditResult(False, f"Failed to propose cell deletion: {str(e)}"))


async def move_cell(
    cell_id: Annotated[str, "Stable ID of the cell to move"],
    anchor_cell_id: Annotated[str, "Cell ID to move relative to"],
    position: Annotated[str, "Move position relative to anchor ('before' or 'after')"],
) -> str:
    """Propose moving one cell before or after another cell."""
    try:
        notebook = get_notebook()
        manager = get_manager()
        if manager is None:
            return str(NotebookEditResult(False, "Manager not initialized"))

        if not notebook or "cells" not in notebook:
            return str(NotebookEditResult(False, "No notebook loaded in memory"))

        if position not in ["before", "after"]:
            return str(NotebookEditResult(False, "position must be 'before' or 'after'"))

        from_index = _find_cell_index_by_id(notebook, cell_id)
        to_anchor_index = _find_cell_index_by_id(notebook, anchor_cell_id)
        if from_index < 0:
            return str(NotebookEditResult(False, f"Cell ID {cell_id} not found"))
        if to_anchor_index < 0:
            return str(NotebookEditResult(False, f"Anchor cell ID {anchor_cell_id} not found"))
        if cell_id == anchor_cell_id:
            return str(NotebookEditResult(False, "Cannot move a cell relative to itself"))

        changes = [
            {
                "type": "move",
                "cell_id": cell_id,
                "anchor_cell_id": anchor_cell_id,
                "position": position,
                "from_index": from_index,
                "index": to_anchor_index,
            }
        ]
        await manager.broadcast({"type": "propose_changes", "changes": changes})
        return str(NotebookEditResult(True, "Move change proposed successfully"))

    except Exception as e:
        return str(NotebookEditResult(False, f"Failed to propose cell move: {str(e)}"))


async def get_cell_content(cell_id: Annotated[str, "Stable ID of the cell to retrieve"]) -> str:
    """Get the content of a cell by stable cell ID."""
    try:
        notebook = get_notebook()
        if not notebook or "cells" not in notebook:
            return str(NotebookEditResult(False, "No notebook loaded in memory"))

        index = _find_cell_index_by_id(notebook, cell_id)
        if index < 0:
            return str(NotebookEditResult(False, f"Cell ID {cell_id} not found"))

        content = notebook["cells"][index].get("source", "")
        if isinstance(content, list):
            content = "".join(content)

        return str(
            NotebookEditResult(
                True,
                f"Successfully retrieved cell content for cell index {index}",
                cell_content=str(content),
            )
        )
    except Exception as e:
        return str(NotebookEditResult(False, f"Failed to get cell content: {str(e)}"))


async def search_notebook(
    query: Annotated[str, "Search query text"],
    keywords: Annotated[Optional[List[str]], "Optional list of keywords for keyword search"] = None,
    top_k: Annotated[int, "Maximum number of semantic results to return"] = 10,
    min_score: Annotated[float, "Minimum similarity score"] = 0.3,
    match_all: Annotated[bool, "For keyword search: whether to require all keywords to match"] = False,
) -> str:
    """
    Search within a Jupyter notebook using semantic search and optional keyword search.
    """
    try:
        from src.agents.search_notebook import get_search_engine, format_search_results

        notebook = get_notebook()
        if not notebook or "cells" not in notebook:
            return "Error: No notebook loaded in memory"

        engine = get_search_engine()
        engine.index_notebook(notebook)

        semantic_results = engine.search(query, top_k=top_k, min_score=min_score)

        keywords = keywords or []
        keyword_results = engine.keyword_search(keywords, match_all=match_all) if keywords else []

        # Merge results and format (format_search_results dedupes by cell_index)
        merged = semantic_results + keyword_results
        return format_search_results(merged)

    except Exception as e:
        logger.error(f"Error searching notebook: {str(e)}")
        return f"Error searching notebook: {str(e)}"


# -----------------------------
# Web tools
# -----------------------------
def search_with_retry(query: str, max_results: int = 10, max_retries: int = 3) -> str:
    """Search using DuckDuckGo and return formatted results."""
    for attempt in range(max_retries):
        try:
            with DDGS() as ddgs:
                results = list(ddgs.text(query, max_results=max_results))

            if not results:
                return "No results found"

            formatted: List[str] = []
            for i, r in enumerate(results, 1):
                formatted.append(f"\n=== Result {i} ===")
                formatted.append(f"URL: {r.get('href', 'N/A')}")
                formatted.append(f"Title: {r.get('title', 'N/A')}")
                formatted.append(f"Snippet: {r.get('body', 'N/A')}")

            return "\n".join(formatted)

        except Exception as e:
            if attempt == max_retries - 1:
                return f"Search failed after {max_retries} attempts: {str(e)}"
            time.sleep(1)

    return "Search failed unexpectedly."


async def scrape_websites(
    urls: Annotated[List[str], "List of URLs to scrape"],
    max_concurrent: Annotated[int, "Maximum number of concurrent browser instances"] = 5,
) -> str:
    """Scrape content from multiple websites concurrently and return formatted text content."""
    try:
        valid_urls = [url for url in urls if validate_url(url)]
        if not valid_urls:
            return "Error: No valid URLs provided"

        results = await process_urls(valid_urls, max_concurrent)

        formatted_output: List[str] = []
        for url, text in zip(valid_urls, results):
            formatted_output.append(f"\n=== Content from {url} ===\n{text}\n{'=' * 80}")

        return "\n".join(formatted_output)

    except Exception as e:
        return f"Error during web scraping: {str(e)}"


async def take_webpage_screenshot(
    url: Annotated[str, "The URL to take a screenshot of"],
    output_path: Annotated[Optional[str], "Optional path to save the screenshot"] = None,
    width: Annotated[int, "Viewport width"] = 1280,
    height: Annotated[int, "Viewport height"] = 720,
) -> str:
    """Take a screenshot of a webpage using Playwright and return the path to the saved image."""
    try:
        result = await take_screenshot(url, output_path, width, height)
        return f"Screenshot saved successfully to: {result}"
    except Exception as e:
        return f"Error taking screenshot: {str(e)}"


def take_webpage_screenshot_sync(
    url: Annotated[str, "The URL to take a screenshot of"],
    output_path: Annotated[Optional[str], "Optional path to save the screenshot"] = None,
    width: Annotated[int, "Viewport width"] = 1280,
    height: Annotated[int, "Viewport height"] = 720,
) -> str:
    """Take a screenshot of a webpage synchronously using Playwright and return the path to the saved image."""
    try:
        result = take_screenshot_sync(url, output_path, width, height)
        return f"Screenshot saved successfully to: {result}"
    except Exception as e:
        return f"Error taking screenshot: {str(e)}"


# -----------------------------
# Tool schema list (STRICT)
# -----------------------------
tools = [
    {
        "type": "function",
        "function": {
            "name": "update_cell",
            "description": "Propose an update for a cell's content identified by stable cell ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "cell_id": {"type": "string", "description": "Stable ID of the cell to update"},
                    "content": {"type": "string", "description": "New content for the cell"},
                    "cell_type": {
                        "type": "string",
                        "enum": ["markdown", "code"],
                        "description": "Type of cell ('markdown' or 'code'). Defaults to 'markdown'.",
                    },
                },
                "required": ["cell_id", "content"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "insert_cell",
            "description": "Propose inserting a new cell before or after an existing cell.",
            "parameters": {
                "type": "object",
                "properties": {
                    "anchor_cell_id": {
                        "type": "string",
                        "description": "Cell ID used as insertion anchor",
                    },
                    "position": {
                        "type": "string",
                        "enum": ["before", "after"],
                        "description": "Insert new cell before or after anchor cell.",
                    },
                    "content": {"type": "string", "description": "Content for inserted cell"},
                    "cell_type": {
                        "type": "string",
                        "enum": ["markdown", "code"],
                        "description": "Type of inserted cell",
                    },
                },
                "required": ["anchor_cell_id", "position", "content"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_cell",
            "description": "Propose deleting a cell identified by stable cell ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "cell_id": {"type": "string", "description": "Stable ID of the cell to delete"},
                },
                "required": ["cell_id"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "move_cell",
            "description": "Propose moving one cell before or after another cell.",
            "parameters": {
                "type": "object",
                "properties": {
                    "cell_id": {"type": "string", "description": "Stable ID of the cell to move"},
                    "anchor_cell_id": {
                        "type": "string",
                        "description": "Anchor cell ID for move position",
                    },
                    "position": {
                        "type": "string",
                        "enum": ["before", "after"],
                        "description": "Place moved cell before or after anchor cell.",
                    },
                },
                "required": ["cell_id", "anchor_cell_id", "position"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_cell_content",
            "description": "Get the content of a cell by stable cell ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "cell_id": {"type": "string", "description": "Stable ID of the cell to retrieve"}
                },
                "required": ["cell_id"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_multiple_cells",
            "description": "Get the content of multiple cells in the notebook in a well-structured format.",
            "parameters": {
                "type": "object",
                "properties": {
                    "cell_indices": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "List of cell indices to retrieve (max 10).",
                    }
                },
                "required": ["cell_indices"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_with_retry",
            "description": "Search the web using DuckDuckGo and return formatted results with URLs and snippets.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query"},
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default 10)",
                    },
                    "max_retries": {
                        "type": "integer",
                        "description": "Maximum number of retry attempts (default 3)",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_notebook",
            "description": "Search within a Jupyter notebook using semantic search and optional keyword search.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Query text used for semantic search"},
                    "keywords": {
                        "type": ["array", "null"],
                        "items": {"type": "string"},
                        "description": "Optional list of keywords for keyword search",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "Maximum number of semantic results to return (default 10)",
                    },
                    "min_score": {
                        "type": "number",
                        "description": "Minimum similarity score (default 0.3)",
                    },
                    "match_all": {
                        "type": "boolean",
                        "description": "For keyword search: require all keywords to match (default false)",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "take_webpage_screenshot",
            "description": "Take a screenshot of a webpage using Playwright and return the path to the saved image.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "The URL to take a screenshot of"},
                    "output_path": {
                        "type": ["string", "null"],
                        "description": "Optional path to save the screenshot. If omitted/null, saves to a temporary file.",
                    },
                    "width": {"type": "integer", "description": "Viewport width (default 1280)"},
                    "height": {"type": "integer", "description": "Viewport height (default 720)"},
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "take_webpage_screenshot_sync",
            "description": "Take a screenshot of a webpage synchronously using Playwright and return the path to the saved image.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "The URL to take a screenshot of"},
                    "output_path": {
                        "type": ["string", "null"],
                        "description": "Optional path to save the screenshot. If omitted/null, saves to a temporary file.",
                    },
                    "width": {"type": "integer", "description": "Viewport width (default 1280)"},
                    "height": {"type": "integer", "description": "Viewport height (default 720)"},
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scrape_websites",
            "description": "Scrape content from multiple websites concurrently and return formatted text content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "urls": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of URLs to scrape",
                    },
                    "max_concurrent": {
                        "type": "integer",
                        "description": "Maximum number of concurrent browser instances (default 5).",
                    },
                },
                "required": ["urls"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_notebook_cells",
            "description": "List index, cell type and summary of each notebook cell.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            "strict": True,
        },
    },
]


# -----------------------------
# Tool dispatcher
# -----------------------------
async def call_function(name: str, args: Union[str, dict]) -> str:
    """
    Call a tool function by name with the given arguments.

    Args:
        name: tool function name
        args: arguments as JSON string or dict

    Returns:
        String result
    """
    # Parse JSON string if args is a string
    if isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except json.JSONDecodeError:
            return f"Error: Invalid JSON arguments - {args}"

    if args is None:
        args = {}

    try:
        function_map = {
            "update_cell": update_cell,
            "insert_cell": insert_cell,
            "delete_cell": delete_cell,
            "move_cell": move_cell,
            "get_multiple_cells": get_multiple_cells,
            "get_cell_content": get_cell_content,
            "search_with_retry": search_with_retry,
            "search_notebook": search_notebook,
            "take_webpage_screenshot": take_webpage_screenshot,
            "take_webpage_screenshot_sync": take_webpage_screenshot_sync,
            "scrape_websites": scrape_websites,
            "list_notebook_cells": list_notebook_cells,
        }

        if name not in function_map:
            return f"Error: Unknown function {name}"

        func = function_map[name]

        # If tool schema allowed nulls, keep them; Python functions accept None for Optional params.
        if asyncio.iscoroutinefunction(func):
            result = await func(**args)
        else:
            result = func(**args)

        return str(result)

    except TypeError as e:
        return f"Error: Invalid arguments for {name} - {str(e)}"
    except Exception as e:
        return f"Error: Function {name} failed - {str(e)}"
