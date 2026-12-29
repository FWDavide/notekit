"""A run's own font, which text typed in Notes does not carry."""

import struct

from notekit import protobuf as p


def _blob(*runs: bytes) -> bytes:
    note = p._encode_field(2, 2, b"ab") + b"".join(p._encode_field(5, 2, r) for r in runs)
    return p._encode_field(2, 2, p._encode_field(3, 2, note))


def test_only_runs_with_a_font_are_returned():
    font = p._encode_field(2, 5, struct.pack("<f", 12.0))
    plain = p._encode_field(1, 0, 1)
    assert p.font_runs(_blob(plain, plain)) == []
    assert p.font_runs(_blob(plain, plain + p._encode_field(3, 2, font))) == [font]


def test_a_malformed_blob_has_none():
    assert p.font_runs(b"") == []
