"""The Markdown of chat answers, and which of its pieces may be file paths.

Runs the browser module (`static/js/md.js`) through node, like `test_turn_flow.py`.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

HARNESS = """
import { readFileSync } from 'node:fs';
import { md, looksLikePath } from './js/md.js';

const { texts, paths } = JSON.parse(readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify({ html: texts.map(md), paths: paths.map(looksLikePath) }));
"""


@pytest.fixture(scope="module")
def node(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("md")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def run(texts=(), paths=()):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                              input=json.dumps({"texts": list(texts), "paths": list(paths)}),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return run


@pytest.fixture(scope="module")
def md(node):
    return lambda text: node(texts=[text])["html"][0]


def candidates(html: str) -> list[str]:
    return re.findall(r'data-path="([^"]*)"', html)


def test_a_table_is_a_table(md):
    html = md("## Plan\n| Sekcja | Zawartość |\n|---|---:|\n| 1 | **CFG-01** i `a|b` |\n"
              "| 2 | x \\| y |\n\nDalej.")
    assert "<h3>Plan</h3><div class=\"md-table\"><table><thead><tr><th>Sekcja</th>" in html
    assert '<th class="a-right">Zawartość</th>' in html
    assert '<td>1</td><td class="a-right"><strong>CFG-01</strong> i <code>a|b</code></td>' in html
    assert '<td class="a-right">x | y</td>' in html
    assert html.endswith("<p>Dalej.</p>")
    assert "|---" not in html


def test_an_uneven_row_loses_nothing(md):
    html = md("a | b\n--|--\nonly\n\n| a | b |\n|---|---|\n| 1 | 2 | 3 |\n| 4 |")
    assert "<td>2 | 3</td>" in html
    assert "<tr><td>4</td><td></td></tr>" in html


def test_pipes_without_a_delimiter_row_stay_text(md):
    assert md("a | b\nc | d") == "<p>a | b c | d</p>"


def test_code_survives_next_to_headings_and_lists(md):
    html = md("# Title\n```sh\nls -la\n\n# not a heading\n```\n- item\n\n"
              "1. step:\n   ```\n   make <x>\n   ```\n2. next")
    assert '<h3>Title</h3><pre class="codeblock"><button type="button" class="code-copy" data-copy-code title="Copy code">copy</button><code>ls -la\n\n# not a heading</code></pre>' in html
    assert '<li>step:<pre class="codeblock"><button type="button" class="code-copy" data-copy-code title="Copy code">copy</button><code>make &lt;x&gt;</code></pre></li><li>next</li>' in html


def test_an_unclosed_fence_is_code_to_the_end(md):
    assert md("text\n```\na **b**") == '<p>text</p><pre class="codeblock"><button type="button" class="code-copy" data-copy-code title="Copy code">copy</button><code>a **b**</code></pre>'


def test_lists_nest_and_keep_their_numbers(md):
    html = md("Done:\n- a\n  - b\n    - c\n- d\n\n3) e\n4) f")
    assert html == ("<p>Done:</p><ul><li>a<ul><li>b<ul><li>c</li></ul></li></ul></li><li>d</li></ul>"
                    '<ol start="3"><li>e</li><li>f</li></ol>')


def test_a_year_does_not_start_a_list(md):
    assert md("It was\n2026. A good year.") == "<p>It was 2026. A good year.</p>"


def test_quotes_rules_and_emphasis(md):
    html = md("> note\n> *second* line\n\n---\n\n~~old~~ _new_")
    assert "<blockquote><p>note <em>second</em> line</p></blockquote><hr>" in html
    assert "<p><del>old</del> <em>new</em></p>" in html


def test_inline_spans_survive_a_soft_wrap(md):
    # How-to docs are hard-wrapped at ~78 columns: a span split by the wrap
    # must still render, and the wrap must become a space, not <br>.
    html = md("the `Anthropic base\nURL` line and **Prove it:** run\n`/status` "
              "now, *not a\nclaude.ai login*.")
    assert html == ("<p>the <code>Anthropic base URL</code> line and "
                    "<strong>Prove it:</strong> run "
                    '<code class="fpath" data-path="/status">/status</code> now, '
                    "<em>not a claude.ai login</em>.</p>")
    assert "<br>" not in html


def test_a_trailing_double_space_is_a_hard_break(md):
    assert md("first line  \nsecond line") == "<p>first line<br>second line</p>"


def test_inline_spans_survive_a_wrap_in_a_list_item(md):
    html = md("- **Claude Code asks to log in** despite the check\n"
              "  passing. Set `ANTHROPIC_AUTH_\n  TOKEN` in the EnvSet.")
    assert html == ("<ul><li><strong>Claude Code asks to log in</strong> despite "
                    "the check passing. Set <code>ANTHROPIC_AUTH_ TOKEN</code> "
                    "in the EnvSet.</li></ul>")


def test_globs_and_names_are_not_emphasis(md):
    html = md("Run *.py and *.js, set my_var_name, 2*3*4, `**kwargs**`, __init__.")
    assert "<em>" not in html and "<strong>" not in html
    assert "<code>**kwargs**</code>" in html and "__init__" in html


def test_html_in_an_answer_is_only_text(md):
    html = md('<img src=x onerror=alert(1)> [a](javascript:alert(1)) `<b>` "q"')
    assert "<img" not in html and "<b>" not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html
    assert "href=\"javascript" not in html
    assert "[a](javascript:alert(1))" in html


def test_links_and_images(md):
    html = md("[docs](https://example.com/a_b) see https://example.com/x?y=1, "
              "(http://a.pl/(1)) ![shot](https://tracker.example/p.png?secret=1)")
    assert '<a href="https://example.com/a_b" target="_blank" rel="noopener noreferrer">docs</a>' in html
    assert 'href="https://example.com/x?y=1"' in html and "</a>," in html
    assert 'href="http://a.pl/(1)"' in html
    assert "<img" not in html and "🖼 shot</a>" in html
    assert candidates(html) == []


def test_paths_are_marked_for_the_file_links(md):
    html = md("Zapisane w `cam_registration/PENTESTY.md` i w raport.md. Zobacz "
              "[app.py](/srv/repo/src/app.py:12), `lite_ui/`, `main.py:3-9`.\n\n"
              "[attachment] uploads/ab12/data.csv")
    assert candidates(html) == [
        "cam_registration/PENTESTY.md", "raport.md", "/srv/repo/src/app.py:12",
        "lite_ui/", "main.py:3-9", "uploads/ab12/data.csv"]
    assert '<a class="fpath" data-path="/srv/repo/src/app.py:12"' in html


def test_a_link_has_one_target(md):
    html = md("[`src/a.py`](src/a.py)")
    assert candidates(html) == ["src/a.py"]
    assert "<code>src/a.py</code></a>" in html


def test_what_looks_like_a_path(node):
    yes = ["a/b.py", "settings.py:42", "docker/", "docker/secrets/pg_password", "Makefile",
           "/abs/x.log", ".env", "my docs/plan v2.md", "file:///tmp/x.txt"]
    no = ["str(exc)", "page_size", "1.2.3", "--flag", "*.py", "https://x.pl/a.js", "a | b",
          "get_all", "../.."]
    assert node(paths=yes + no)["paths"] == [True] * len(yes) + [False] * len(no)
