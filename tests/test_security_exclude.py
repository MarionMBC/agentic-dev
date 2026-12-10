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


import pytest


@pytest.mark.parametrize("bad", ["vendor/**", ["*"], ["**"], [""], ["./"], ["**/*"], [1], ["**/**"], ["***"],
                                 ["?*"], ["*/*"], ["*.*"], ["[a-z]*"], ["**/*.py"]])
def test_exclude_invalido_se_rechaza(bad):
    with pytest.raises(ValueError):
        security.validate_exclude(bad)


def test_secretos_nunca_se_excluyen():
    r = {"scanners": {"secrets": {"findings": [{"file": "vendor/x.js", "category": "secret", "severity": "high"}]}}}
    assert security.apply_exclude(r, ["vendor/**"]) == 0
    assert len(r["scanners"]["secrets"]["findings"]) == 1


def test_rutas_windows_mayusculas_y_sin_ruta():
    r = {"scanners": {"sast": {"findings": [{"file": "Vendor\\Lib\\x.js"}, {"file": ""}, {"file": "vendors_own/x.py"}]}}}
    assert security.apply_exclude(r, ["vendor/**"]) == 1
    assert [f["file"] for f in r["scanners"]["sast"]["findings"]] == ["", "vendors_own/x.py"]


def test_glob_por_segmentos():
    r = {"scanners": {"sast": {"findings": [{"file": f} for f in
         ["vendor/a.js", "vendors_own/x.py", "pkg/node_modules/m/i.js", "node_modules/n.js", "third_party/x.js",
          "third_party/sub/y.js", "src/main.py"]]}}}
    n = security.apply_exclude(r, ["vendor/a.js", "**/node_modules/**", "third_party/*.js"])
    left = [f["file"] for f in r["scanners"]["sast"]["findings"]]
    assert n == 4 and left == ["vendors_own/x.py", "third_party/sub/y.js", "src/main.py"]


@pytest.mark.parametrize("bad", [["."], [".."], ["../**"], ["a/../**"], ["c:/**"]])
def test_patrones_que_no_coinciden_nunca_se_rechazan(bad):
    with pytest.raises(ValueError):
        security.validate_exclude(bad)


def test_glob_muchos_dobles_asteriscos_es_rapido():
    import time
    pat = "vendor/" + "**/c/" * 10 + "zz"
    path = "vendor/" + "/".join(["c"] * 30) + "/x"
    t = time.perf_counter()
    r = {"scanners": {"sast": {"findings": [{"file": path}] * 50}}}
    assert security.apply_exclude(r, [pat, "vendor/" + "**/" * 10 + "zz"]) == 0
    assert time.perf_counter() - t < 1
