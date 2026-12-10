from agentic_dev import security


def _res():
    return {"scanners": {
        "sast": {"findings": [{"file": "vendor/lib/x.js", "severity": "high"}, {"file": "app/main.py", "severity": "high"}]},
        "deps": {"findings": [{"file": "requirements.txt", "path": "third_party/skill/requirements.txt", "severity": "high"},
                              {"file": "requirements.txt", "path": "requirements.txt", "severity": "high"}]},
    }}


def test_exclude_quita_rutas_vendorizadas():
    r = _res()
    assert security.apply_exclude(r, ["vendor/**", "third_party"]) == 2
    files = [f.get("path") or f["file"] for s in r["scanners"].values() for f in s["findings"]]
    assert files == ["app/main.py", "requirements.txt"]


def test_sin_exclude_no_cambia_nada():
    r = _res()
    assert security.apply_exclude(r, None) == 0
    assert sum(len(s["findings"]) for s in r["scanners"].values()) == 4
