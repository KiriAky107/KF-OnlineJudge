"""FreeProblemSet XML with no DTDs, external entities, image fetches or attachment writes."""

import hashlib
import re
from collections.abc import Iterable
from decimal import Decimal
from html import escape
from html.parser import HTMLParser
from typing import BinaryIO
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

from kf_oj.contracts.judging_v2 import Language
from kf_oj.contracts.problem_exchange import MAX_EXCHANGE_BYTES, MAX_EXCHANGE_PROBLEMS
from kf_oj.contracts.problem_io import ProblemIO
from kf_oj.modules.problems.exchange_format import (
    MAX_CASES,
    MAX_SAMPLES,
    ExchangeError,
    ExchangeProblem,
    combine_statement,
    split_statement,
)

KF_NAMESPACE = "urn:kf-oj:problem-exchange:1"
KF = "{" + KF_NAMESPACE + "}"
UNITS_TIME = {"s": 1000, "ms": 1}
UNITS_MEMORY = {"mb": 1024**2, "mib": 1024**2, "kb": 1024, "kib": 1024, "b": 1}
XML_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
RAW_HTML = {"script", "style", "iframe", "object", "svg", "math", "template"}
BLOCK_HTML = {"br", "p", "div", "li", "ul", "ol", "table", "tr", "td", "th", "pre"}


class FPSTree(ET.TreeBuilder):
    def __init__(self):
        super().__init__()
        self.depth, self.elements = 0, 0

    def doctype(self, name, public_id, system_id):
        # The parser calls this for every declaration, even UTF-16 or empty DTDs.
        raise ExchangeError("problem exchange XML DOCTYPE forbidden")

    def start(self, tag, attrs):
        self.depth += 1
        self.elements += 1
        if self.depth > 32 or self.elements > 30_000 or len(attrs) > 16:
            raise ExchangeError("problem exchange size limit")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


class StatementHTML(HTMLParser):
    """Keep text and block breaks. Discard raw markup, image URLs and embedded scripts."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.raw_tags: list[str] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in RAW_HTML:
            self.raw_tags.append(tag)
        if not self.raw_tags and tag in BLOCK_HTML:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.raw_tags and self.raw_tags[-1] == tag:
            self.raw_tags.pop()
        if not self.raw_tags and tag in BLOCK_HTML - {"br"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.raw_tags:
            self.parts.append(data)


def _statement(item: ET.Element, name: str) -> str:
    element = item.find(name)
    if element is None:
        return ""
    # Some producers put markup in CDATA, others use inline XML elements.
    markup = (element.text or "") + "".join(
        ET.tostring(child, encoding="unicode") for child in element
    )
    parser = StatementHTML()
    parser.feed(markup)
    parser.close()
    return "".join(parser.parts).strip()


def _number(item, tag, units, default):
    element = item.find(tag)
    if element is None:
        raise ExchangeError("problem exchange fields invalid")
    text = (element.text or "").strip()
    unit = element.get("unit", default).strip().lower()
    if unit not in units or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,12})?", text):
        raise ExchangeError("problem exchange fields invalid")
    value = Decimal(text) * units[unit]
    if value != int(value):
        raise ExchangeError("problem exchange fields invalid")
    return int(value)


def _pairs(item: ET.Element, prefix: str, limit: int):
    inputs = item.findall(prefix + "_input")
    outputs = item.findall(prefix + "_output")
    if len(inputs) != len(outputs) or len(inputs) > limit:
        raise ExchangeError("problem exchange cases invalid")
    names = [node.get("name") for node in inputs]
    if prefix == "test" and any(node.get("name") is not None for node in inputs + outputs):
        by_name = {node.get("name"): node for node in outputs}
        if (
            None in by_name
            or len(by_name) != len(outputs)
            or len(set(names)) != len(inputs)
            or set(names) != by_name.keys()
        ):
            raise ExchangeError("problem exchange cases invalid")
        outputs = [by_name[name] for name in names]
    if any(len(node) for node in inputs + outputs):
        raise ExchangeError("problem exchange cases invalid")
    return tuple(
        ((i.text or "").encode(), (o.text or "").encode())
        for i, o in zip(inputs, outputs, strict=True)
    )


def _slug(item, title):
    slug = item.findtext(KF + "slug") or item.findtext("remote_id")
    if not slug and (url := item.findtext("url")):
        # Read an ordinary HUSTOJ problem.php?id= link as metadata only.
        parsed = urlsplit(url.strip())
        if parsed.path.endswith("/problem.php") or parsed.path == "problem.php":
            slug = parse_qs(parsed.query, max_num_fields=20).get("id", [""])[0]
    if slug:
        return slug.strip().lower()
    normalized = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60]
    return normalized or "fps-" + hashlib.sha256(title.encode()).hexdigest()[:12]


def _read_item(item):
    if any(item.find(tag) is not None for tag in ("spj", "tpj", "interactor")):
        raise ExchangeError("problem exchange judging mode unsupported")
    title = (item.findtext("title") or "").strip()
    input_file = item.findtext(KF + "input-file")
    output_file = item.findtext(KF + "output-file")
    scores = item.findall(KF + "points")
    return ExchangeProblem(
        slug=_slug(item, title),
        title=title,
        statement=combine_statement(
            _statement(item, "description"),
            input=_statement(item, "input"),
            output=_statement(item, "output"),
            hint=_statement(item, "hint"),
        ),
        time_limit_ms=_number(item, "time_limit", UNITS_TIME, "s"),
        memory_limit_bytes=_number(item, "memory_limit", UNITS_MEMORY, "mb"),
        cases=_pairs(item, "test", MAX_CASES),
        samples=_pairs(item, "sample", MAX_SAMPLES),
        source=_statement(item, "source") or None,
        tags=tuple(dict.fromkeys(tag.text for tag in item.findall(KF + "tag") if tag.text)),
        io=ProblemIO(
            io_mode="file" if input_file or output_file else "stdio",
            input_file=input_file,
            output_file=output_file,
        ),
        languages=tuple(
            dict.fromkeys(Language(node.text) for node in item.findall(KF + "language"))
        )
        or None,
        oi_points=tuple(int(node.text) for node in scores) if scores else None,
    )


def read_fps(payload: bytes):
    try:
        root = ET.fromstring(payload, parser=ET.XMLParser(target=FPSTree()))
    except (ET.ParseError, LookupError):
        raise ExchangeError("problem exchange XML invalid") from None
    items = root.findall("item")
    if (
        root.tag != "fps"
        or root.get("version", "1.2") not in {"1.1", "1.2", "1.3", "1.4", "1.5", "1.6"}
        or not 1 <= len(items) <= MAX_EXCHANGE_PROBLEMS
    ):
        raise ExchangeError("problem exchange XML invalid")
    return "fps", tuple(_read_item(item) for item in items)


def _xml_text(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        raise ExchangeError("problem exchange requires XML text") from None
    if XML_ILLEGAL.search(text):
        raise ExchangeError("problem exchange requires XML text")
    return text


def _write_item(file, problem):
    file.write(b"<item>")

    def element(tag, text, **attrs):
        node = ET.Element(tag, attrs)
        if text is not None and XML_ILLEGAL.search(text):
            raise ExchangeError("problem exchange requires XML text")
        node.text = text
        xml = ET.tostring(node, encoding="utf-8").replace(b"\r", b"&#13;")
        if file.tell() + len(xml) > MAX_EXCHANGE_BYTES - len(b"</item>\n</fps>\n"):
            raise ExchangeError("problem exchange size limit")
        file.write(xml)

    element("title", problem.title)
    seconds = format(Decimal(problem.time_limit_ms) / 1000, "f")
    memory = format(Decimal(problem.memory_limit_bytes) / 1024**2, "f")
    element("time_limit", seconds, unit="s")
    if problem.memory_limit_bytes % 1024**2:
        if problem.memory_limit_bytes % 1024:
            memory, unit = str(problem.memory_limit_bytes), "b"
        else:
            memory, unit = str(problem.memory_limit_bytes // 1024), "kb"
    else:
        unit = "mb"
    element("memory_limit", memory, unit=unit)
    fields = split_statement(problem.statement)
    for tag in ("description", "input", "output"):
        element(tag, _export_statement(fields[tag]))
    for i, o in problem.samples:
        element("sample_input", _xml_text(i))
        element("sample_output", _xml_text(o))
    for index, (i, o) in enumerate(problem.cases, 1):
        element("test_input", _xml_text(i), name=str(index))
        element("test_output", _xml_text(o), name=str(index))
    element("hint", _export_statement(fields["hint"]))
    element("source", _export_statement(problem.source or ""))

    # FPS 1.2 has no identifier, tag, file-IO or OI scoring field.
    element("kf:slug", problem.slug)
    for tag in problem.tags:
        element("kf:tag", tag)
    for language in problem.languages or ():
        element("kf:language", language.value)
    if problem.io.io_mode == "file":
        element("kf:input-file", problem.io.input_file)
        element("kf:output-file", problem.io.output_file)
    for points in problem.oi_points or ():
        element("kf:points", str(points))
    file.write(b"</item>\n")


def _export_statement(value):
    if not value:
        return ""
    return '<div style="white-space:pre-wrap">' + escape(value) + "</div>"


def write_fps(file: BinaryIO, problems: Iterable[ExchangeProblem]):
    file.write(
        b'<?xml version="1.0" encoding="UTF-8"?>\n'
        b'<fps version="1.2" xmlns:kf="urn:kf-oj:problem-exchange:1">\n'
        b'<generator name="KF-OnlineJudge" />\n'
    )
    for problem in problems:
        _write_item(file, problem)
    file.write(b"</fps>\n")
