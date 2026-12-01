"""Speed: the checks parse the same module files and cut source segments thousands of times per run
(a profile: 60 of 175 s in ast.get_source_segment re-splitting the whole file per call, 23 s in ast.parse
of the same texts). Cache both; trees are only read, never changed, so sharing them is safe."""
import ast
import functools

_parse = ast.parse
_split = ast._splitlines_no_ff
_std_segment = ast.get_source_segment


@functools.lru_cache(maxsize=512)
def _parsed(source):
    return _parse(source)


def parse(source, *args, **kwargs):
    if args or kwargs or not isinstance(source, str):
        return _parse(source, *args, **kwargs)
    return _parsed(source)


@functools.lru_cache(maxsize=64)
def _lines(source):
    return [ln.encode() for ln in _split(source)]


def get_source_segment(source, node, *, padded=False):
    """ast.get_source_segment with the file split once (same result, same rules)."""
    try:
        if node.end_lineno is None or node.end_col_offset is None:
            return None
        lineno, end_lineno = node.lineno - 1, node.end_lineno - 1
        col_offset, end_col_offset = node.col_offset, node.end_col_offset
    except AttributeError:
        return None
    lines = _lines(source)
    if end_lineno >= len(lines):
        return None
    if end_lineno == lineno:
        return lines[lineno][col_offset:end_col_offset].decode()
    padding = ast._pad_whitespace(lines[lineno][:col_offset].decode()) if padded else ""
    first = padding + lines[lineno][col_offset:].decode()
    last = lines[end_lineno][:end_col_offset].decode()
    return "".join([first] + [ln.decode() for ln in lines[lineno + 1:end_lineno]] + [last])


_walk = ast.walk
_walked = {}


def walk(node):
    """ast.walk with a whole module's node list kept: the checks walk the same module trees over and over (a profile:
    66 of 139 s in ast.walk). Same nodes, same order; any other node walks as before."""
    if type(node) is not ast.Module:
        return _walk(node)
    hit = _walked.get(id(node))
    if hit is None or hit[0] is not node:
        if len(_walked) > 256:                    # the trees stay alive while listed here
            _walked.clear()
        hit = _walked[id(node)] = (node, list(_walk(node)))
    return iter(hit[1])


ast.parse = parse
ast.get_source_segment = get_source_segment
ast.walk = walk


if __name__ == "__main__":                        # same segments as the stdlib on this very file
    src = open(__file__).read()
    for n in ast.walk(_parse(src)):
        for pad in (False, True):
            assert get_source_segment(src, n, padded=pad) == _std_segment(src, n, padded=pad), n
    assert parse(src) is parse(src) and parse(src, mode="exec") is not parse(src)
    tree = parse(src)
    assert list(walk(tree)) == list(_walk(tree)) and list(walk(tree)) == list(_walk(tree))
    print("ok")
