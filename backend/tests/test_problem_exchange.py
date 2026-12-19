import io
import json
import stat
import zipfile
from dataclasses import replace

import pytest

from kf_oj.modules.problems.exchange import _decode
from kf_oj.modules.problems.exchange_format import ExchangeError
from kf_oj.modules.problems.exchange_fps import write_fps
from kf_oj.modules.problems.exchange_zip import write_hoj


def test_hoj_batch_round_trip_and_unsafe_members():
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as file:
        for number in (10, 20):
            stem = f"problem_{number}"
            file.mkdir(stem)
            file.writestr(stem + "/info", b'{"testCases":[]}')
            file.writestr(stem + "/1.in", b"hidden\r\n")
            file.writestr(stem + "/1.out", bytes([0x80, 0x0A]))
            file.writestr(
                stem + ".json",
                json.dumps(
                    {
                        "problem": {
                            "problemId": f"P{number}",
                            "title": f"Problem {number}",
                            "description": "Compute the answer",
                            "input": "A number",
                            "output": "The answer",
                            "hint": "Use arithmetic",
                            "source": "HOJ fixture",
                            "examples": "<input>1\n</input><output>2\n</output>",
                            "timeLimit": 1500,
                            "memoryLimit": 256,
                            "isFileIO": True,
                            "ioReadFileName": "problem.in",
                            "ioWriteFileName": "problem.out",
                        },
                        "judgeMode": "default",
                        "samples": [{"input": "1.in", "output": "1.out"}],
                        "tags": ["implementation"],
                        "languages": ["C++"],
                    }
                ),
            )
    kind, problems = _decode(archive.getvalue())
    assert kind == "hoj"
    assert [problem.slug for problem in problems] == ["p10", "p20"]
    problem = problems[0]
    assert problem.cases == ((b"hidden\r\n", b"\x80\n"),)
    assert problem.samples == ((b"1\n", b"2\n"),)
    assert problem.tags == ("implementation",)
    assert (problem.time_limit_ms, problem.memory_limit_bytes) == (1500, 256 * 1024**2)
    assert problem.io.input_file == "problem.in"
    assert "## Hint\n\nUse arithmetic" in problem.statement
    output = io.BytesIO()
    write_hoj(output, problems)
    assert _decode(output.getvalue()) == ("hoj", problems)

    weighted = replace(
        problem,
        judge_mode="spj",
        checker_source="int main() {}",
        oi_points=(100,),
        checker_score_unit="percent",
    )
    output = io.BytesIO()
    write_hoj(output, (weighted,))
    assert _decode(output.getvalue()) == ("hoj", (weighted,))
    legacy = io.BytesIO()
    write_hoj(legacy, (replace(weighted, checker_score_unit=None),))
    with pytest.raises(ExchangeError, match="checkerScoreUnit"):
        _decode(legacy.getvalue())

    for entry in (zipfile.ZipInfo("../outside"), zipfile.ZipInfo("problem_10/link")):
        if entry.filename.endswith("link"):
            entry.create_system = 3
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        invalid = io.BytesIO(archive.getvalue())
        with zipfile.ZipFile(invalid, "a") as file:
            file.writestr(entry, b"unused")
        with pytest.raises(ExchangeError, match="ZIP unsafe or invalid"):
            _decode(invalid.getvalue())


def test_fps_round_trip_named_cases_and_doctype_rejection():
    item = """<item>
      <title>Sum &amp; product</title><url>https://example.test/problem.php?id=101</url>
      <time_limit unit="s">1.25</time_limit><memory_limit unit="kb">65536</memory_limit>
      <description><![CDATA[<p>Add the numbers.</p><img src="bad"><script>skip me</script>]]>
      </description><input>Two numbers</input><output>The sum</output>
      <sample_input>1 1&#13;&#10;</sample_input><sample_output>2&#10;</sample_output>
      <test_input name="1">1 2</test_input><test_input name="2">2 3</test_input>
      <test_output name="2">5</test_output><test_output name="1">3</test_output>
      <hint>Use addition</hint><source>FPS fixture</source>
      <img><src>ignored.png</src><base64>eA==</base64></img><kf:tag>math</kf:tag>
    </item>"""
    payload = (
        '<fps version="1.5" xmlns:kf="urn:kf-oj:problem-exchange:1">'
        + item
        + item.replace("id=101", "id=102")
        + "</fps>"
    )
    kind, problems = _decode(payload.encode())
    assert kind == "fps"
    assert [problem.slug for problem in problems] == ["101", "102"]
    problem = problems[0]
    assert problem.statement.startswith("Add the numbers.\n\n## Input")
    assert "skip me" not in problem.statement
    assert problem.cases == ((b"1 2", b"3"), (b"2 3", b"5"))
    assert problem.samples == ((b"1 1\r\n", b"2\n"),)
    assert problem.tags == ("math",)
    assert (problem.time_limit_ms, problem.memory_limit_bytes) == (1250, 64 * 1024**2)
    output = io.BytesIO()
    write_fps(output, problems)
    assert _decode(output.getvalue()) == ("fps", problems)

    documents = (
        '<!DOCTYPE fps SYSTEM "urn:example:unused">' + payload,
        '<!DOCTYPE fps [<!ENTITY fixture SYSTEM "urn:example:unused">]>'
        + payload.replace("Sum &amp; product", "&fixture;"),
    )
    for document, encoding in zip(documents, ("utf-8", "utf-16"), strict=True):
        with pytest.raises(ExchangeError, match="XML DOCTYPE forbidden"):
            _decode(document.encode(encoding))
