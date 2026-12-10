import os


def test_security_fuerza_utf8_para_escaneres_hijos():
    os.environ.pop("PYTHONUTF8", None)
    import importlib
    import agentic_dev.security as sec
    importlib.reload(sec)
    assert os.environ.get("PYTHONUTF8") == "1"
