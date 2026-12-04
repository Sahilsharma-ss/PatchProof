from app.services.parser.extractors.sql.extractor import SqlExtractor


def parse(src, path="db/schema.sql", dialect=None):
    return SqlExtractor(dialect=dialect).extract_source(src, path)


def walk(symbols):
    for s in symbols:
        yield s
        yield from walk(s.children)


def of_type(info, t):
    return [s for s in walk(info.symbols) if s.symbol_type == t]


def named(info, t, name):
    return next(s for s in walk(info.symbols) if s.symbol_type == t and s.name == name)


def refs(info, kind=None, role=None, name=None):
    return [r for r in info.references if (kind is None or r.kind == kind) and (role is None or r.qualifier == role)
            and (name is None or r.name == name)]
