import os
import random
import struct
import time

import pytest

import fakes
from xwa_drydock import pe


def read(tmp_path, data):
    path = tmp_path / "program.exe"
    path.write_bytes(data)
    return pe.product_version(path)


def make_pe64(version):
    """The same file with a PE32+ header, which is 16 bytes longer."""
    data = bytearray(fakes.make_exe(version))
    optional = 0x80 + 24
    struct.pack_into("<H", data, 0x80 + 20, 240)
    header = struct.pack("<H", 0x20B) + bytes(106) + data[optional + 92:optional + 96 + 128 + 40]
    data[optional:optional + len(header)] = header
    return bytes(data)


@pytest.mark.parametrize("version", ["2.02.00", "2, 2, 0, 0", "1.0"])
def test_string_version(tmp_path, version):
    assert read(tmp_path, fakes.make_exe(version)) == version
    assert read(tmp_path, make_pe64(version)) == version


def test_value_length_in_bytes(tmp_path):
    data = bytearray(fakes.make_exe("2.02.00"))
    key = data.index("ProductVersion".encode("utf-16-le"))
    assert struct.unpack_from("<H", data, key - 4) == (8,)
    for length in (16, 0, 0xFFFF):
        struct.pack_into("<H", data, key - 4, length)
        assert read(tmp_path, data) == "2.02.00"


def test_fixed_version_when_there_is_no_string(tmp_path):
    data = bytearray(fakes.make_exe(""))
    fixed = data.index(struct.pack("<I", 0xFEEF04BD))
    struct.pack_into("<II", data, fixed + 16, 2 << 16 | 2, 3 << 16 | 4)
    assert read(tmp_path, data) == "2.2.3.4"
    renamed = fakes.make_exe("9.9").replace("ProductVersion".encode("utf-16-le"), "ProductVersiom".encode("utf-16-le"))
    assert read(tmp_path, renamed) == "0.1.0.0"


@pytest.mark.parametrize("data", [b"", b"MZ", b"MZ" + b"\xff" * 100, b"\0" * 5000, b"text" * 1000])
def test_not_a_program(tmp_path, data):
    assert read(tmp_path, data) is None


def test_not_a_file(tmp_path):
    os.mkfifo(tmp_path / "pipe")
    for path in (tmp_path, tmp_path / "missing", tmp_path / "pipe", "a\0b"):
        assert pe.product_version(path) is None


def test_no_resources(tmp_path):
    data = bytearray(fakes.make_exe())
    struct.pack_into("<I", data, 0x80 + 24 + 92, 2)
    assert read(tmp_path, data) is None


def test_resource_directory_that_contains_itself(tmp_path):
    data = bytearray(fakes.make_exe())
    for offset in (0, 24, 48):
        struct.pack_into("<HH", data, 0x400 + offset + 12, 0xFFFF, 0xFFFF)
        struct.pack_into("<II", data, 0x400 + offset + 16, 16, 0x80000000)
    data += bytes(200_000)
    start = time.monotonic()
    assert read(tmp_path, data) is None
    assert time.monotonic() - start < 5


def test_fuzz(tmp_path):
    rng = random.Random(202)
    whole = fakes.make_exe(padding=0)
    used = 0x400 + 88 + len(fakes.version_resource("2.02.00"))
    for _ in range(4000):
        data = bytearray(whole)
        for _ in range(rng.randrange(0, 6)):
            data[rng.randrange(used)] = rng.choice((0, 1, 0x7F, 0x80, 0xFF, rng.randrange(256)))
        if rng.random() < 0.4:
            del data[rng.randrange(len(data)):]
        result = read(tmp_path, data)
        assert result is None or isinstance(result, str)


@pytest.mark.parametrize("a, b, same", [
    ("2.02.00", "2, 2, 0, 0", True), ("2.02", "2.2.0.0", True), (" 2.02 ", "2.2", True), ("0", "0.0", True),
    ("2.02", "2.20", False), ("2.2.0.1", "2.2", False), ("2.02 beta", "2.02", False), ("", "", True),
    ("beta", "beta", True), ("beta", "Beta", False), ("", "0", False), ("9" * 5000, "9", False),
])
def test_same_version(a, b, same):
    assert pe.same_version(a, b) is same
    assert pe.same_version(b, a) is same
