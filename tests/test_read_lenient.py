from agentic_dev.cli import _read_text_lenient


def test_tests_md_con_byte_cp1252_no_rompe(tmp_path):
    p = tmp_path / "tests.md"
    p.write_bytes("LCP 0.9".encode("utf-8") + b"\xa0" + "s · ✓".encode("utf-8"))
    out = _read_text_lenient(p)
    assert out.startswith("LCP 0.9")
    assert "✓" in out
