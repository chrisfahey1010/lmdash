import shlex
from pathlib import Path
from types import SimpleNamespace


class DemoLibrary:
    def __init__(self):
        self.items = [{"id": "m1", "path": "/models/some model.gguf"}]
        self.saved = []

    def models(self):
        return self.items

    def add(self, path):
        return self.items[0]

    def scan(self):
        return {"seen": 1}

    def presets(self, model_id):
        return self.saved

    def save_preset(self, model_id, name, options):
        row = {"id": "p1", "name": name, "options": options}
        self.saved.append(row)
        return row


def test_end_to_end_api_contract():
    from lmdash.api import create_app

    lib = DemoLibrary()
    launches = []

    def build(binary, model, opts):
        if opts.get("mtp"):
            raise ValueError("No MTP tensors")
        return [
            str(binary),
            "-m",
            model["path"],
            "--alias",
            "test model",
            "--port",
            str(opts["port"]),
        ]

    def launch(*args, configuration):
        launches.append((args, configuration))
        return {"state": "loading"}

    b = SimpleNamespace(
        library=lib,
        root=Path("/models"),
        binary=Path("/bin/llama-server"),
        capabilities=lambda _: {"available": True},
        build_argv=build,
        gpu=lambda: None,
        services=lambda: [],
        control=lambda i, a: {"id": i},
        runs=SimpleNamespace(
            launch=launch,
            logs=lambda: ["line"],
            status=lambda: {"state": "idle"},
            stop=lambda run_id: {"state": "idle"},
        ),
    )
    app = create_app(backend=b, port=7878)
    with TestClient(
        app, base_url="http://localhost:7878", headers={"X-LMDash-Request": "1"}
    ) as c:
        assert c.get("/api/library").json()["models"] == lib.items
        assert c.get("/api/status").json() == {
            "run": {"state": "idle"},
            "services": [],
            "gpu": None,
        }
        assert c.get("/api/logs").json()["lines"] == ["line"]
        assert c.post("/api/library/scan", json={}).is_success
        assert c.post(
            "/api/library/add", json={"path": "/models/some model.gguf"}
        ).is_success
        body = {"model_id": "m1", "options": {"port": 8080}}
        r = c.post("/api/preview", json=body)
        assert r.is_success
        assert shlex.split(r.json()["command"]) == r.json()["argv"]
        assert c.post(
            "/api/presets/m1", json={"name": "Coding", "options": body["options"]}
        ).is_success
        assert c.get("/api/presets/m1").json()["presets"][0]["name"] == "Coding"
        assert c.post("/api/launch", json={**body, "expected_run_id": "abc"}).is_success
        assert launches == [((r.json()["argv"], "test model", 8080, "abc"), body)]
        assert c.post(
            "/api/launch", json={**body, "options": {"port": 7878}}
        ).is_client_error
        assert (
            c.post("/api/launch", json={**body, "options": {"mtp": True}}).json()[
                "detail"
            ]
            == "No MTP tensors"
        )
        assert len(launches) == 1
        assert c.post("/api/stop", json={"expected_run_id": "abc"}).is_success
        assert c.post("/api/stop", json={}).is_client_error
        assert c.get("/api/presets/notfound").status_code == 404
        assert c.post("/api/services/higgs/start", json={}).is_success


from fastapi.testclient import TestClient


def test_refresh_one_models_projectors_preserves_presets_and_does_not_scan_library(tmp_path):
    from lmdash.api import create_app
    from lmdash.engine import build_argv
    from lmdash.library import Library
    from test_engine import fake_build
    from test_library import gguf

    root = tmp_path / 'models'
    library = Library(tmp_path / 'db', root)
    model = library.add(str(gguf(root / 'release' / 'model.gguf')))
    model_id = model['id']
    options = library.presets(model_id)[0]['options']
    library.save_preset(model_id, 'Custom', dict(options, context=2048))
    original = library.presets(model_id)
    projector = gguf(root / 'release' / 'mmproj-F16.gguf', arch='clip')
    gguf(root / 'unrelated' / 'new.gguf')
    backend = SimpleNamespace(library=library, binary=fake_build(tmp_path / 'llama-server'), build_argv=build_argv)
    with TestClient(create_app(backend=backend, port=7878), base_url='http://localhost:7878',
                    headers={'X-LMDash-Request': '1'}) as c:
        assert c.post('/api/library/unknown/refresh', json={}).status_code == 404
        refreshed = c.post(f'/api/library/{model_id}/refresh', json={})
        assert refreshed.is_success, refreshed.text
        assert refreshed.json()['model']['projectors'] == [str(projector)]
        assert len(library.models()) == 1
        assert library.presets(model_id) == original
        preview = c.post('/api/preview', json={'model_id': model_id, 'options': dict(options, projector=str(projector))})
        assert preview.is_success, preview.text
        argv = preview.json()['argv']
        assert argv[argv.index('--mmproj') + 1] == str(projector)


def test_local_only_and_no_cross_origin_actions():
    from lmdash.api import create_app

    app = create_app(backend=object(), port=7878)
    with TestClient(app, base_url="http://127.0.0.1:7878") as c:
        assert c.get("/api/health").json() == {"app": "lmdash", "status": "ok"}
        assert (
            c.get("/api/health", headers={"Host": "other.example:7878"}).status_code
            == 403
        )
        for headers in (
            {},
            {"X-LMDash-Request": "1", "Origin": "http://localhost:3333"},
        ):
            assert (
                c.post("/api/library/scan", json={}, headers=headers).status_code == 403
            )
        r = c.get("/api/health")
        assert r.headers["x-frame-options"] == "DENY"
