from xml.parsers import expat

from core.parsed_source import ParsedUnit, ParseIssue


MAX_BYTES = 16 * 1024**2
MAX_RECORDS = 25_000
MAX_TEXT = 2 * 1024**2
_MAX_XML_DEPTH = 64
_MAX_XML_ELEMENTS = 100_000


class ParseFailure(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class ParseBuffer:
    def __init__(self):
        self.units: list[ParsedUnit] = []
        self.issues: list[ParseIssue] = []
        self._text = 0

    def _check_count(self):
        if len(self.units) + len(self.issues) >= MAX_RECORDS:
            raise ParseFailure("LIMIT_EXCEEDED", "Parsed record count exceeds the limit")

    def add(self, unit: ParsedUnit):
        self._check_count()
        try:
            unit.text.encode("utf-8")
        except UnicodeError:
            raise ParseFailure("PARSE_ERROR", "Parser returned invalid Unicode") from None
        self._text += len(unit.text) + sum(map(len, unit.xml_path)) + len(unit.attribute or "")
        if self._text > MAX_TEXT:
            raise ParseFailure("LIMIT_EXCEEDED", "Extracted text exceeds the limit")
        self.units.append(unit)

    def issue(self, issue: ParseIssue):
        self._check_count()
        self.issues.append(issue)


def xml_name(name: str) -> str:
    namespace, separator, local = name.rpartition("\x1f")
    return f"{{{namespace}}}{local}" if separator else name


def parse_xml_events(data: bytes, *, start, end=None, text=None):
    parser = expat.ParserCreate(namespace_separator="\x1f")
    depth, elements = 0, 0

    def reject_dtd(*_):
        raise ParseFailure("XML_DTD_FORBIDDEN", "XML document type and entity declarations are excluded")

    def on_start(name, attrs):
        nonlocal depth, elements
        depth += 1
        elements += 1
        if depth > _MAX_XML_DEPTH or elements > _MAX_XML_ELEMENTS:
            raise ParseFailure("LIMIT_EXCEEDED", "XML structure exceeds the inspection limits")
        start(xml_name(name), {xml_name(key): value for key, value in attrs.items()},
              parser.CurrentLineNumber)

    def on_end(name):
        nonlocal depth
        if end is not None:
            end(xml_name(name), parser.CurrentLineNumber)
        depth -= 1

    parser.StartDoctypeDeclHandler = reject_dtd
    parser.EntityDeclHandler = reject_dtd
    parser.ExternalEntityRefHandler = reject_dtd
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartElementHandler = on_start
    parser.EndElementHandler = on_end
    if text is not None:
        parser.CharacterDataHandler = lambda value: text(value, parser.CurrentLineNumber)
    try:
        parser.Parse(data, True)
    except ParseFailure:
        raise
    except expat.ExpatError as error:
        raise ParseFailure("PARSE_ERROR", f"Malformed XML near line {error.lineno}") from None
    except (LookupError, ValueError):
        raise ParseFailure("PARSE_ERROR", "XML encoding is unsupported or invalid") from None
