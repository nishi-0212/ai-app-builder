"""A file whose AI answer is cut off at the output limit is continued and joined, then checked before saving."""

from __future__ import annotations

import pytest

from app.schemas.generation import PlannedFile
from app.services.generation.code_generator import (
    CodeGenerationError,
    generate_file,
    join_continuation,
    looks_complete,
)
from app.services.llm.base_provider import CompletionResult
from app.services.llm.provider_manager import AIContext

APP_JS = (
    "const api = async (path) => {\n"
    "  const res = await fetch(path);\n"
    "  if (!res.ok) throw new Error('Request failed');\n"
    "  return res.json();\n"
    "};\n\n"
    "function render(tasks) {\n"
    "  const list = document.getElementById('list');\n"
    "  list.innerHTML = '';\n"
    "  for (const t of tasks) {\n"
    "    const li = document.createElement('li');\n"
    "    li.textContent = t.title;\n"
    "    list.appendChild(li);\n"
    "  }\n"
    "}\n\n"
    "api('/api/tasks').then(render);\n"
)


class ScriptedAI:
    """Answers in turn from a list of (text, finish_reason), and records what it was asked."""

    def __init__(self, answers: list[tuple[str, str]]):
        self.answers = list(answers)
        self.requests = []

    async def complete(self, request, ctx):
        self.requests.append(request)
        text, reason = self.answers.pop(0)
        return CompletionResult(provider="together", model="m", text=text, finish_reason=reason)


TARGET = PlannedFile(path="static/app.js", file_type="javascript", purpose="The page script", depends_on=[],
                     generation_order=1)


async def write(ai) -> str:
    out = await generate_file(ai, AIContext(), project_brief="A to-do app", plan_listing="static/app.js",
                              target=TARGET, generated={}, max_output_tokens=1000, context_chars=1000)
    return out.content


@pytest.mark.anyio
async def test_a_cut_off_answer_is_continued_and_joined_into_the_complete_file() -> None:
    first, rest = APP_JS[:200], APP_JS[200:]
    # The continuation repeats the last line it saw and wraps itself in a code fence, as models often do.
    repeated = first[first.rindex("\n", 0, len(first) - 1) + 1:]
    ai = ScriptedAI([("```javascript\n" + first, "length"), ("```js\n" + repeated + rest + "```", "stop")])
    assert await write(ai) == APP_JS
    follow_up = ai.requests[1].messages
    assert [m.role for m in follow_up] == ["system", "user", "assistant", "user"]
    assert "Continue EXACTLY where it stopped" in follow_up[-1].content


@pytest.mark.anyio
async def test_a_file_cut_off_several_times_is_joined_from_every_part() -> None:
    parts = [APP_JS[:120], APP_JS[120:260], APP_JS[260:]]
    ai = ScriptedAI([(parts[0], "length"), (parts[1], "max_tokens"), (parts[2], "stop")])
    assert await write(ai) == APP_JS


@pytest.mark.anyio
async def test_an_unfinished_join_starts_over_compactly_with_a_higher_limit() -> None:
    half = APP_JS[:APP_JS.index("list.appendChild")]  # inside render(), inside the loop
    # Continued, but the model then claims it is done while brackets are still open: not saved as is.
    ai = ScriptedAI([(half, "length"), ("  // done\n", "stop"), (APP_JS, "stop")])
    assert await write(ai) == APP_JS
    retry = ai.requests[2]
    assert "too long and got cut off" in retry.messages[-1].content and retry.max_output_tokens == 2000


@pytest.mark.anyio
async def test_it_gives_up_with_a_clear_message_instead_of_saving_half_a_file() -> None:
    ai = ScriptedAI([(APP_JS[:100], "length")] * 8)
    with pytest.raises(CodeGenerationError, match="could not finish static/app.js"):
        await write(ai)


def test_completeness_checks() -> None:
    assert looks_complete("a.py", "def f():\n    return 1\n") and not looks_complete("a.py", "def f(:\n")
    assert looks_complete("a.json", '{"a": 1}') and not looks_complete("a.json", '{"a": ')
    assert looks_complete("i.html", "<html><body></body></html>") and not looks_complete("i.html", "<html><body>")
    assert looks_complete("a.js", "const s = '}{'; // )\nf({a: [1]});") and not looks_complete("a.js", "f({a: [1")
    assert looks_complete("s.css", "a { color: red; }") and not looks_complete("s.css", "a { color: red;")
    assert join_continuation("line one\nline tw", "line two\nline three") == "line one\nline two\nline three"


INVOICE_JS = (
    "const SELLER_STATE = 'Karnataka';\n"
    "const GREETING = \"Thank you for your business, see you again soon\";\n"
    "function invoiceState(items) {\n"
    "  return {\n"
    "    seller_state: SELLER_STATE,\n"
    "    note: GREETING,\n"
    "    total: items.reduce((sum, item) => sum + item.price, 0),\n"
    "  };\n"
    "}\n"
    "document.getElementById('save-btn').addEventListener('click', () => console.log(invoiceState([])));\n"
)


def _cut_inside(text: str, marker: str, offset: int) -> tuple[str, str, str]:
    """(first part, the unfinished line written again in full + the rest, the rest from the next character)."""
    at = text.index(marker) + offset
    line_start = text.rfind("\n", 0, at) + 1
    return text[:at], text[line_start:], text[at:]


@pytest.mark.anyio
@pytest.mark.parametrize("marker, offset", [
    ("SELLER_STATE,", 2),          # in the middle of a word: "SE|LLER_STATE"
    ("for your business", 8),      # in the middle of a string
    ("    note:", 0),              # exactly at the start of a line
])
async def test_a_cut_anywhere_is_joined_exactly_when_the_line_is_written_again(marker: str, offset: int) -> None:
    first, again, _ = _cut_inside(INVOICE_JS, marker, offset)
    ai = ScriptedAI([(first, "length"), (again, "stop")])
    assert await write_path(ai, "static/app.js") == INVOICE_JS


@pytest.mark.anyio
@pytest.mark.parametrize("marker, offset", [("SELLER_STATE,", 2), ("for your business", 8), ("    note:", 0)])
async def test_a_cut_anywhere_is_joined_exactly_when_the_model_goes_on_from_the_next_character(
        marker: str, offset: int) -> None:
    first, _, rest = _cut_inside(INVOICE_JS, marker, offset)
    ai = ScriptedAI([(first, "length"), (rest, "stop")])
    assert await write_path(ai, "static/app.js") == INVOICE_JS


@pytest.mark.anyio
async def test_letters_lost_at_the_join_are_caught_and_the_file_is_written_again() -> None:
    first, _, rest = _cut_inside(INVOICE_JS, "SELLER_STATE,", 2)
    damaged = rest[len("LLER_ST"):]  # the model skipped some letters: "SE" + "ATE," = "SEATE,"
    assert "seller_state: SEATE," in first + damaged
    ai = ScriptedAI([(first, "length"), (damaged, "stop"), (INVOICE_JS, "stop")])
    assert await write_path(ai, "static/app.js") == INVOICE_JS
    assert len(ai.requests) == 3  # the damaged join was not saved: the file was written again


@pytest.mark.anyio
async def test_a_damaged_python_join_is_caught_too() -> None:
    code = "TAX_RATE = 0.18\n\n\ndef total(amount):\n    return amount * (1 + TAX_RATE)\n"
    first, _, rest = _cut_inside(code, "TAX_RATE)", 3)
    ai = ScriptedAI([(first, "length"), (rest[4:], "stop"), (code, "stop")])  # "TAX" + "RATE)" = TAXRATE
    assert await write_path(ai, "app/money.py") == code
    assert len(ai.requests) == 3


async def write_path(ai, path: str) -> str:
    target = PlannedFile(path=path, file_type="code", purpose="x", depends_on=[], generation_order=1)
    out = await generate_file(ai, AIContext(), project_brief="An invoice app", plan_listing=path,
                              target=target, generated={}, max_output_tokens=1000, context_chars=1000)
    return out.content
