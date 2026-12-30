"""json.loads() and json.dumps() for the stand-ins, which start more than a thousand times.

The module json takes a quarter of the time of such a start, for imports that no stand-in needs.
Its two parts in C do all the work, and these are the same ones.
"""

try:
    from _json import encode_basestring_ascii, make_encoder, make_scanner

    class Usual(object):
        strict, object_hook, object_pairs_hook = True, None, None
        parse_float, parse_int, parse_constant = float, int, float

    _read = make_scanner(Usual)
    _write = make_encoder(None, None, encode_basestring_ascii, None, ": ", ", ", False, False, True)

    def loads(text):
        return _read(text.strip(), 0)[0]

    def dumps(value):
        return "".join(_write(value, 0))

except (ImportError, TypeError):  # Another Python may have them in another form.
    from json import dumps, loads  # noqa: F401
