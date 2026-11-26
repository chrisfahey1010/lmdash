import json
from pathlib import Path
import socket
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def profile(tmp_path, monkeypatch):
    for name, path in {"HOME": "home", "XDG_CONFIG_HOME": "config", "XDG_DATA_HOME": "data",
                       "XDG_STATE_HOME": "state", "PATH": "bin"}.items():
        monkeypatch.setenv(name, str(tmp_path / path))
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    return tmp_path


def cli(*args):
    # -S proves the command doesn't depend on FastAPI, Uvicorn or other site packages.
    return subprocess.run([sys.executable, "-B", "-S", "-m", "lmdash", *map(str, args)],
                          cwd=ROOT, capture_output=True, text=True, timeout=10)


def test_preflight_is_redacted_and_does_not_write(profile):
    root = profile / 'private-gguf-root'
    root.mkdir()
    binary = profile / 'bin/llama-server'
    binary.parent.mkdir()
    marker = profile / 'executed'
    binary.write_text(f'#!/bin/sh\ntouch "{marker}"\necho private-candidate-output\n')
    binary.chmod(0o700)
    before = set(profile.rglob('*'))
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        port = listener.getsockname()[1]
        result = cli('setup', 'preflight', '--json', '--model-root', root,
                     '--observe-llm-port', port)
        listener.setblocking(False)
        with pytest.raises(BlockingIOError):
            listener.accept()
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out['schema_version'] == 1
    assert out['checks']['observe_llm_port']['reason'] == 'port_in_use'
    assert out['checks']['llama_server_on_path']['status'] == 'candidate'
    assert out['checks']['model_root']['status'] == 'available'
    assert str(profile) not in result.stdout + result.stderr
    assert 'private-' not in result.stdout + result.stderr
    assert set(profile.rglob('*')) == before
    details = cli('setup', 'preflight', '--details', '--json', '--model-root', root)
    assert details.returncode == 0
    assert str(root) in details.stdout and str(binary) in details.stdout
    assert not marker.exists()


def test_apply_rejects_stale_plan_without_mutating_config(profile):
    config = profile / 'config/lmdash/config.toml'
    config.parent.mkdir(parents=True, mode=0o700)
    config.write_bytes(b'version = 1\n')
    config.chmod(0o600)
    with socket.socket() as endpoint:
        endpoint.bind(('127.0.0.1', 0))
        endpoint.listen()
        port = endpoint.getsockname()[1]
        planned = cli('setup', 'plan', '--json', '--observe-llm-port', port)
        assert planned.returncode == 0, planned.stdout + planned.stderr
        plan_id = json.loads(planned.stdout)['plan_id']
        assert config.read_bytes() == b'version = 1\n'
        revised = b'version = 1\n# private-external-edit\n'
        config.write_bytes(revised)
        applied = cli('setup', 'apply', '--json', plan_id)
        assert applied.returncode == 2, applied.stderr
        assert json.loads(applied.stdout)['checks']['plan']['reason'] == 'plan_stale'
        assert config.read_bytes() == revised
        endpoint.setblocking(False)
        with pytest.raises(BlockingIOError):
            endpoint.accept()
    assert b'private-external-edit' not in applied.stdout.encode()


def test_apply_twice_preserves_unselected_values(profile):
    from lmdash.settings import Settings

    config = profile / 'config/lmdash/config.toml'
    config.parent.mkdir(parents=True, mode=0o700)
    original = (b'# legacy profile\r\nobserve_llm_port  =  12345   # keep\r\n'
                b'llama_binary = "/private/synthetic/binary"\r\n'
                b'[unknown]\r\nsecret = "private-config-sentinel"\r\nnumber = nan')
    config.write_bytes(original)
    config.chmod(0o644)
    planned = cli('setup', 'plan', '--json', '--observe-llm-port', 24001)
    assert planned.returncode == 0, planned.stdout + planned.stderr
    out = json.loads(planned.stdout)
    assert out['checks']['change_observe_llm_port']['values'] == {'before': 12345, 'after': 24001}
    assert config.read_bytes() == original
    plan_id = out['plan_id']
    receipt, = (profile / 'state/lmdash/setup-plans').glob('*.json')
    assert receipt.name == f'{plan_id}.json'
    assert receipt.stat().st_mode & 0o777 == 0o600
    assert receipt.parent.stat().st_mode & 0o777 == 0o700
    assert 'private-config-sentinel' not in receipt.read_text()
    applied = cli('setup', 'apply', '--json', plan_id)
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert json.loads(applied.stdout)['checks']['plan']['reason'] == 'config_applied'
    actual = config.stat()
    assert actual.st_mode & 0o777 == 0o600
    assert config.read_bytes() == original.replace(b'12345', b'24001')
    assert Settings.load().legacy
    assert Settings.load().observe_llm_port == 24001
    assert Settings.load().root == profile / 'home/LLM'
    again = cli('setup', 'apply', '--json', plan_id)
    assert again.returncode == 0
    assert json.loads(again.stdout)['checks']['plan']['reason'] == 'already_applied'
    assert config.stat().st_ino == actual.st_ino
    assert 'private-' not in planned.stdout + planned.stderr + applied.stdout + applied.stderr


def test_apply_with_shared_xdg_config_and_state(profile, monkeypatch):
    from lmdash.settings import Settings

    monkeypatch.setenv('XDG_STATE_HOME', str(profile / 'config'))
    root = profile / 'models'
    root.mkdir()
    planned = cli('setup', 'plan', '--json', '--model-root', root)
    assert planned.returncode == 0, planned.stdout + planned.stderr
    applied = cli('setup', 'apply', '--json', json.loads(planned.stdout)['plan_id'])
    assert applied.returncode == 0, applied.stdout + applied.stderr
    actual = Settings.load()
    assert actual.config_path.parent == actual.state
    assert actual.root == root
    assert (actual.state / 'config.lock').stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('alias', ['symlink', 'hardlink'])
def test_apply_refuses_aliased_config_lock(profile, alias):
    config = profile / 'config/lmdash/config.toml'
    config.parent.mkdir(parents=True, mode=0o700)
    target = profile / 'other-private-file'
    target.write_bytes(b'unchanged')
    target.chmod(0o600)
    lock = config.with_name('config.lock')
    if alias == 'symlink':
        lock.symlink_to(target)
    else:
        lock.hardlink_to(target)
    root = profile / 'models'
    root.mkdir()
    planned = cli('setup', 'plan', '--json', '--model-root', root)
    assert planned.returncode == 0, planned.stdout + planned.stderr
    applied = cli('setup', 'apply', '--json', json.loads(planned.stdout)['plan_id'])
    assert applied.returncode != 0
    assert not config.exists()
    assert target.read_bytes() == b'unchanged'


def test_engine_preview_does_not_execute_and_apply_validates(profile):
    from lmdash.settings import Settings

    binary = profile / 'fixture-server'
    marker = profile / 'engine-ran'
    binary.write_text(f'''#!/bin/sh
printf '%s\n' "$1" >> "{marker}"
case "$1" in
    --version) echo 'version: private-binary-output' ;;
    --help) printf '%s\n' '-m, --model' '-c, --ctx-size' '-ngl, --gpu-layers' '-np, --parallel' '--alias' '--host' '--port' ;;
    *) exit 5 ;;
esac
''')
    binary.chmod(0o700)
    planned = cli('setup', 'plan', '--json', '--llama-binary', binary)
    assert planned.returncode == 0, planned.stdout + planned.stderr
    out = json.loads(planned.stdout)
    assert out['checks']['llama_binary']['status'] == 'candidate'
    assert not marker.exists()
    applied = cli('setup', 'apply', '--json', out['plan_id'])
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert json.loads(applied.stdout)['checks']['llama_binary']['reason'] == 'engine_capabilities_verified'
    assert marker.read_text().splitlines() == ['--version', '--help']
    assert Settings.load().binary == binary
    assert 'private-binary-output' not in applied.stdout + applied.stderr
    assert str(binary) not in planned.stdout + applied.stdout + applied.stderr


@pytest.mark.parametrize('pinned,missing', [
    (False, '--alias'), (False, None), (True, None), (True, '--device'),
    (True, '--no-kv-offload'), (True, '--no-op-offload'), (True, '--no-mmproj'), (True, '--offline'),
])
def test_cli_engine_registration_matches_basic_launch_requirements(profile, pinned, missing):
    binary = profile / 'fixture-server'
    version = ('version: 1.0.0-dev (build 12359, commit b1b770d90)' if pinned else
               'version: 0.1.2-dev (build 10523, commit d59d455fd)')
    gpu_flag = '-ngl' if pinned or missing else '--n-gpu-layers'
    flags = ['--model', '--alias', '--ctx-size', gpu_flag, '--host', '--port']
    if pinned:
        flags += ['-np', '--device', '--no-kv-offload', '--no-op-offload', '--no-mmproj', '--offline']
    if missing == '--alias':
        # Parallel slots aren't a substitute for a served alias. A mention of
        # the flag in help prose is not an option declaration, either.
        flags += ['-np', 'Configure the served name using --alias.']
    names = ' '.join(f"'{flag}'" for flag in flags if flag != missing)
    binary.write_text(f'''#!/bin/sh
case "$1" in
    --version) printf '%s\\n' 'build metadata' '{version}' ;;
    --help) printf '%s\\n' {names} ;;
    *) exit 5 ;;
esac
''')
    binary.chmod(0o700)
    config = profile / 'config/lmdash/config.toml'
    planned = cli('setup', 'plan', '--json', '--llama-binary', binary)
    assert planned.returncode == 0, planned.stdout + planned.stderr
    applied = cli('setup', 'apply', '--json', json.loads(planned.stdout)['plan_id'])
    checks = json.loads(applied.stdout)['checks']
    if missing:
        assert applied.returncode == 2, applied.stdout + applied.stderr
        assert checks['llama_binary']['reason'] == 'engine_candidate_unsupported'
        assert not config.exists()
    else:
        assert applied.returncode == 0, applied.stdout + applied.stderr
        assert checks['llama_binary']['reason'] == 'engine_capabilities_verified'
        assert config.is_file()


def test_browser_engine_candidates_do_not_trust_path_or_cli_receipts(profile):
    from lmdash.setup import apply, engine_candidates, plan_engine_candidate

    binary = profile / 'home/.local/bin/llama-server'
    binary.parent.mkdir(parents=True, mode=0o700)
    marker = profile / 'engine-ran'
    binary.write_text(f'#!/bin/sh\nprintf ran > "{marker}"\n')
    binary.chmod(0o700)
    (profile / 'bin').symlink_to(binary.parent)
    assert 'configured' not in engine_candidates()
    assert plan_engine_candidate(str(binary)).exit_code == 2
    preview = cli('setup', 'plan', '--json', '--llama-binary', binary)
    assert preview.returncode == 0
    blocked = apply(json.loads(preview.stdout)['plan_id'])
    assert blocked.checks['llama_binary'].reason == 'engine_candidate_not_trusted'
    assert not marker.exists()

    pinned = profile / 'data/lmdash/engines/llama-b12359/llama-server'
    pinned.parent.mkdir(parents=True, mode=0o700)
    pinned.symlink_to(binary)
    assert engine_candidates()['pinned'].reason == 'engine_candidate_not_trusted'
    pinned.unlink()
    pinned.write_bytes(binary.read_bytes())
    pinned.chmod(0o700)
    assert engine_candidates()['pinned'].status == 'candidate'
    plan = plan_engine_candidate('pinned')
    assert plan.exit_code == 0
    assert not marker.exists()


def test_doctor_reports_local_health_without_connecting(profile):
    config = profile / 'config/lmdash/config.toml'
    config.parent.mkdir(parents=True, mode=0o700)
    with socket.socket() as endpoint:
        endpoint.bind(('127.0.0.1', 0))
        endpoint.listen()
        port = endpoint.getsockname()[1]
        config.write_text(f'version = 1\nobserve_llm_port = {port}\n')
        config.chmod(0o600)
        before = set(profile.rglob('*'))
        result = cli('doctor', '--json')
        assert result.returncode == 2
        out = json.loads(result.stdout)
        assert out['command'] == 'doctor' and out['schema_version'] == 1
        assert out['checks']['config']['reason'] == 'config_valid'
        assert out['checks']['app_runtime']['reason'] == 'app_dependencies_missing'
        assert out['checks']['observe_llm_port']['reason'] == 'endpoint_configured_not_checked'
        assert out['checks']['comfyui_port']['status'] == 'not_configured'
        endpoint.setblocking(False)
        with pytest.raises(BlockingIOError):
            endpoint.accept()
    assert set(profile.rglob('*')) == before
    assert str(profile) not in result.stdout + result.stderr


def test_config_symlink_is_not_used_by_setup_or_doctor(profile):
    config = profile / 'config/lmdash/config.toml'
    config.parent.mkdir(parents=True, mode=0o700)
    config.write_text('version = 1\n')
    config.chmod(0o600)
    plan = cli('setup', 'plan', '--json', '--comfyui-port', 23002)
    assert plan.returncode == 0, plan.stdout + plan.stderr
    target = profile / 'private-other-client.toml'
    data = b'version = 1\n# private-other-client-sentinel\n'
    target.write_bytes(data)
    config.unlink()
    config.symlink_to(target)
    for args in (('setup', 'preflight'), ('doctor',), ('setup', 'apply', json.loads(plan.stdout)['plan_id'])):
        result = cli(*args, '--json')
        assert result.returncode == 1, result.stdout + result.stderr
        assert 'private-' not in result.stdout + result.stderr
        assert config.is_symlink() and target.read_bytes() == data


def test_preflight_golden_json_and_no_abbreviated_details(profile):
    result = cli('setup', 'preflight', '--json')
    available = lambda reason: {'status': 'available', 'reason': reason, 'action': None}
    absent = lambda reason, action=None: {'status': 'not_configured', 'reason': reason, 'action': action}
    assert result.returncode == 0 and result.stderr == ''
    assert len(result.stdout.splitlines()) == 1
    assert json.loads(result.stdout) == {
        'schema_version': 1, 'command': 'preflight', 'status': 'ok',
        'checks': {
            'linux': available('linux'), 'python': available('python_supported'),
            'config': absent('config_missing'), 'catalog': absent('catalog_missing'),
            'user_manager': absent('user_manager_unavailable', 'use_foreground'),
            'llama_server_on_path': absent('path_candidate_missing'),
            'strata_on_path': absent('path_candidate_missing'),
            'model_root': absent('model_root_not_selected', 'choose_model_root'),
            'dashboard_port': absent('port_not_selected'),
            'observe_llm_port': absent('port_not_selected'), 'comfyui_port': absent('port_not_selected'),
        },
    }
    result = cli('setup', 'preflight', '--json', '--det')
    assert result.returncode == 2
    assert json.loads(result.stdout)['checks']['arguments']['reason'] == 'invalid_arguments'
    assert str(profile) not in result.stdout + result.stderr


def test_concurrent_apply_obeys_writer_lock(profile):
    from lmdash.settings import ProfilePaths, locked_config

    config = profile / 'config/lmdash/config.toml'
    config.parent.mkdir(parents=True, mode=0o700)
    config.write_text('version = 1\n')
    config.chmod(0o600)
    first = cli('setup', 'plan', '--json', '--comfyui-port', 23002)
    second = cli('setup', 'plan', '--json', '--observe-llm-port', 23003)
    assert first.returncode == second.returncode == 0
    first_id, second_id = (json.loads(plan.stdout)['plan_id'] for plan in (first, second))
    with locked_config(ProfilePaths.load()):
        blocked = cli('setup', 'apply', first_id, '--json')
        assert blocked.returncode == 2
        assert json.loads(blocked.stdout)['checks']['config']['reason'] == 'config_busy'
        assert config.read_text() == 'version = 1\n'

    assert cli('setup', 'apply', first_id).returncode == 0
    stale = cli('setup', 'apply', second_id, '--json')
    assert stale.returncode == 2
    assert json.loads(stale.stdout)['checks']['plan']['reason'] == 'plan_stale'
    assert 'observe_llm_port' not in config.read_text()


@pytest.mark.parametrize('kind,reason', [
    ('missing', 'engine_candidate_missing'),
    ('no_exec', 'engine_candidate_unexecutable'),
    ('bad_format', 'engine_candidate_unexecutable'),
    ('unsupported', 'engine_candidate_unsupported'),
])
def test_unusable_engine_does_not_write_config(profile, kind, reason):
    binary = profile / 'private-engine-path'
    if kind != 'missing':
        binary.write_text('private-engine-body-sentinel' if kind == 'bad_format'
                          else '#!/bin/sh\necho private-engine-stdout-sentinel\n')
        binary.chmod(0o600 if kind == 'no_exec' else 0o700)
    result = cli('setup', 'plan', '--json', '--llama-binary', binary)
    if kind in {'unsupported', 'bad_format'}:
        assert result.returncode == 0
        result = cli('setup', 'apply', json.loads(result.stdout)['plan_id'], '--json')
    assert result.returncode == 2
    assert json.loads(result.stdout)['checks']['llama_binary']['reason'] == reason
    assert 'private-engine-' not in result.stdout + result.stderr
    assert not (profile / 'config/lmdash/config.toml').exists()


def test_unsupported_toml_edit_does_not_create_a_receipt(profile):
    config = profile / 'config/lmdash/config.toml'
    config.parent.mkdir(parents=True, mode=0o700)
    original = b'version = 1\n"observe_llm_port" = 20000\n[other]\nobserve_llm_port = 20000\n'
    config.write_bytes(original)
    config.chmod(0o600)
    result = cli('setup', 'plan', '--json', '--observe-llm-port', 20002)
    assert result.returncode == 1
    assert json.loads(result.stdout)['checks']['config']['reason'] == 'config_not_editable'
    assert config.read_bytes() == original
    assert not (profile / 'state').exists()


def test_browser_engine_probe_does_not_inherit_path_or_credentials(profile, monkeypatch):
    from lmdash.setup import apply, plan_engine_candidate

    monkeypatch.setenv('EXAMPLE_API_KEY', 'synthetic-private-key')
    pinned = profile / 'data/lmdash/engines/llama-b12359/llama-server'
    pinned.parent.mkdir(parents=True, mode=0o700)
    pinned.write_text(f'''#!/bin/sh
if [ -n "$EXAMPLE_API_KEY" ] || [ "$PATH" = "{profile / 'bin'}" ]; then
    exit 9
fi
case "$1" in
    --version) echo 'version: 12359' ;;
    --help) printf '%s\n' '-m, --model' '-c, --ctx-size' '-ngl, --gpu-layers' '-np, --parallel' '--alias' '--host' '--port' ;;
    *) exit 5 ;;
esac
''')
    pinned.chmod(0o700)
    preview = plan_engine_candidate('pinned')
    assert preview.plan_id is not None
    result = apply(preview.plan_id)
    assert result.exit_code == 0, result.public()
    assert result.checks['llama_binary'].reason == 'engine_capabilities_verified'


def test_engine_replaced_during_version_probe_is_not_run_for_help(profile):
    binary = profile / 'fixture-server'
    substitute = profile / 'substitute'
    marker = profile / 'substitute-ran'
    substitute.write_text(f'#!/bin/sh\nprintf ran > "{marker}"\n')
    substitute.chmod(0o700)
    binary.write_text(f'''#!/bin/sh
[ "$1" = --version ] || exit 9
mv "{substitute}" "{binary}"
echo 'version: 1'
''')
    binary.chmod(0o700)
    planned = cli('setup', 'plan', '--json', '--llama-binary', binary)
    assert planned.returncode == 0, planned.stdout + planned.stderr
    applied = cli('setup', 'apply', '--json', json.loads(planned.stdout)['plan_id'])
    assert not marker.exists()
    assert applied.returncode == 2
    assert json.loads(applied.stdout)['checks']['llama_binary']['reason'] == 'engine_candidate_changed'
    assert not (profile / 'config/lmdash/config.toml').exists()


def test_reapplying_configured_engine_plan_does_not_probe_twice(profile):
    from lmdash.setup import apply, plan_engine_candidate

    binary = profile / 'fixture-server'
    marker = profile / 'engine-ran'
    binary.write_text(f'''#!/bin/sh
printf '%s\n' "$1" >> "{marker}"
case "$1" in
    --version) echo 'version: 1' ;;
    --help) printf '%s\n' '-m, --model' '-c, --ctx-size' '-ngl, --gpu-layers' '-np, --parallel' '--alias' '--host' '--port' ;;
    *) exit 5 ;;
esac
''')
    binary.chmod(0o700)
    config = profile / 'config/lmdash/config.toml'
    config.parent.mkdir(parents=True, mode=0o700)
    config.write_text(f'version = 1\nllama_binary = {json.dumps(str(binary))}\n')
    config.chmod(0o600)
    inode = config.stat().st_ino
    planned = plan_engine_candidate('configured')
    assert planned.plan_id and not marker.exists()
    assert apply(planned.plan_id).checks['llama_binary'].reason == 'engine_capabilities_verified'
    assert apply(planned.plan_id).checks['plan'].reason == 'already_applied'
    assert marker.read_text().splitlines() == ['--version', '--help']
    assert config.stat().st_ino == inode


def test_preflight_rejects_dashboard_and_observer_on_same_port(profile):
    with socket.socket() as spare:
        spare.bind(('127.0.0.1', 0))
        port = spare.getsockname()[1]
    result = cli('setup', 'preflight', '--json', '--dashboard-port', port, '--observe-llm-port', port)
    assert result.returncode == 2
    checks = json.loads(result.stdout)['checks']
    assert checks['observe_llm_port']['status'] == 'conflict'
    assert checks['observe_llm_port']['reason'] == 'port_conflicts_with_config'
    assert not list(profile.iterdir())


def test_doctor_callback_only_receives_selected_configured_port(profile):
    from lmdash.setup import Check, doctor

    config = profile / 'config/lmdash/config.toml'
    config.parent.mkdir(parents=True, mode=0o700)
    config.write_text('version = 1\nobserve_llm_port = 24011\ncomfyui_port = 24012\n')
    config.chmod(0o600)
    calls = []

    def probe(endpoint, port):
        calls.append((endpoint, port))
        return Check('reachable', 'endpoint_verified', details={'body': 'private-model-id'})

    assert doctor(probe=probe).checks['comfyui_port'].status == 'candidate'
    assert not calls
    result = doctor(check_endpoint='comfyui', probe=probe)
    assert calls == [('comfyui', 24012)]
    assert result.checks['observe_llm_port'].status == 'candidate'
    assert result.checks['comfyui_port'].status == 'reachable'
    assert 'private-model-id' not in json.dumps(result.public(details=True))


def test_doctor_cli_checks_selected_running_server_without_exposing_model_ids(profile, monkeypatch, capsys):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    import lmdash.endpoints as endpoints
    from lmdash.setup import cli as setup_cli

    received = []

    class OpenAIModels(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append(self.path)
            body = b'{"data":[{"id":"private-model-sentinel"}]}'
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    with HTTPServer(('127.0.0.1', 0), OpenAIModels) as server:
        port = server.server_port
        config = profile / 'config/lmdash/config.toml'
        config.parent.mkdir(parents=True, mode=0o700)
        config.write_text(f'version = 1\nobserve_llm_port = {port}\n')
        config.chmod(0o600)

        def identify(endpoint, *, registered_binary):
            assert endpoint.port == port and registered_binary is None
            return endpoints.ListenerKind.RUNNING_SERVER

        monkeypatch.setattr(endpoints, 'classify_listener', identify)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            setup_cli(['doctor', '--json'])
            unchecked = json.loads(capsys.readouterr().out)['checks']['observe_llm_port']
            assert unchecked['status'] == 'candidate' and received == []
            setup_cli(['doctor', '--json', '--details', '--check-endpoint', 'observe-llm'])
            output = capsys.readouterr().out
            assert json.loads(output)['checks']['observe_llm_port']['status'] == 'reachable'
            assert 'private-model-sentinel' not in output and received == ['/v1/models']
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_configured_endpoint_conflict_never_reaches_doctor_probe(profile):
    from lmdash.setup import doctor

    config = profile / 'config/lmdash/config.toml'
    config.parent.mkdir(parents=True, mode=0o700)
    config.write_text('version = 1\nport = 24011\nobserve_llm_port = 24011\n')
    config.chmod(0o600)
    result = doctor(check_endpoint='observe-llm', probe=lambda *_: pytest.fail('probed a conflicting port'))
    assert result.exit_code == 2
    assert result.checks['observe_llm_port'].reason == 'port_conflicts_with_config'


def test_apply_preserves_legacy_without_config_when_catalog_exists(profile):
    from lmdash.settings import Settings

    catalog = profile / 'data/lmdash/library.sqlite3'
    catalog.parent.mkdir(parents=True)
    catalog.write_bytes(b'private legacy catalog fixture')
    before = Settings.load()
    assert before.legacy and not before.config_path.exists()
    planned = cli('setup', 'plan', '--json', '--observe-llm-port', 24012)
    assert planned.returncode == 0, planned.stdout + planned.stderr
    assert not before.config_path.exists()
    applied = cli('setup', 'apply', '--json', json.loads(planned.stdout)['plan_id'])
    assert applied.returncode == 0, applied.stdout + applied.stderr
    after = Settings.load()
    assert after.legacy and after.observe_llm_port == 24012
    assert (after.root, after.binary, after.strata_binary, after.maya_root) == (
        before.root, before.binary, before.strata_binary, before.maya_root)
    assert catalog.read_bytes() == b'private legacy catalog fixture'
